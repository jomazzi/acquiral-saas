import csv
import io
import uuid
from datetime import date, datetime

from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file, Response
from flask_login import login_required, current_user

from app.extensions import db
from app.decorators import admin_required
from app.models.accounting import Account, Project, JournalEntry, JournalLine, bank_overdraft_warning
from app.models.audit import record_audit
from app.models.payroll import Employee, PayrollRun, Payslip
from app.payroll.uk_paye import (
    NI_CATEGORIES,
    STUDENT_LOAN_PLANS,
    EMPLOYMENT_ALLOWANCE_ANNUAL,
    DEFAULT_UK_PENSION_EMPLOYEE_PCT,
    DEFAULT_UK_PENSION_EMPLOYER_PCT,
    uk_tax_year_and_month,
)
from app.pdf.payslip_pdf import generate_payslip_pdf
from app.pdf.hmrc_p32_pdf import generate_hmrc_p32_pdf

payroll_bp = Blueprint("payroll", __name__)


def _parse_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, AttributeError, TypeError):
        return None


def _parse_float_opt(val):
    if val is None or str(val).strip() == "":
        return None
    return float(val)


def _employee_prior_ytd(employee_id, tax_year, before_tax_month, exclude_run_id=None):
    """Sums prior posted UK payslips for this employee within the same UK tax year."""
    if not tax_year:
        return {}
    q = (
        Payslip.query.join(PayrollRun, Payslip.run_id == PayrollRun.id)
        .filter(
            Payslip.employee_id == employee_id,
            PayrollRun.status == "posted",
            PayrollRun.tax_year == tax_year,
            PayrollRun.tax_month < before_tax_month,
        )
    )
    if exclude_run_id is not None:
        q = q.filter(PayrollRun.id != exclude_run_id)
    prior_slips = q.all()
    return {
        "gross": round(sum(s.gross or 0.0 for s in prior_slips), 2),
        "taxable_pay": round(sum(s.taxable_pay or 0.0 for s in prior_slips), 2),
        "paye": round(sum(s.paye or 0.0 for s in prior_slips), 2),
        "employee_ni": round(sum(s.employee_ni or 0.0 for s in prior_slips), 2),
        "employer_ni": round(sum(s.employer_ni or 0.0 for s in prior_slips), 2),
        "pension_employee": round(sum(s.pension_employee or 0.0 for s in prior_slips), 2),
        "student_loan": round(
            sum((s.student_loan or 0.0) + (s.postgrad_loan_deduction or 0.0) for s in prior_slips), 2
        ),
    }


def _compute_run_employment_allowance(org, tax_year, total_employer_ni, exclude_run_id=None):
    """Computes how much of the £10,500/yr UK Employment Allowance offsets this run's Employer NI."""
    if not (org and org.is_uk and org.employment_allowance_claimed and tax_year):
        return 0.0
    q = PayrollRun.query.filter_by(status="posted", tax_year=tax_year)
    if exclude_run_id is not None:
        q = q.filter(PayrollRun.id != exclude_run_id)
    used_before = sum(r.employment_allowance_used or 0.0 for r in q.all())
    remaining = max(EMPLOYMENT_ALLOWANCE_ANNUAL - used_before, 0.0)
    return round(min(max(total_employer_ni, 0.0), remaining), 2)


# ---------------------------------------------------------------------------
# UK HMRC Employer Settings
# ---------------------------------------------------------------------------

@payroll_bp.route("/payroll/uk-settings", methods=["GET", "POST"])
@login_required
@admin_required
def uk_employer_settings():
    org = current_user.organization
    if not org.is_uk:
        flash("UK HMRC Employer Settings are only available for United Kingdom organisations.", "error")
        return redirect(url_for("payroll.payroll_runs"))
    if request.method == "POST":
        org.paye_reference = request.form.get("paye_reference", "").strip() or None
        org.accounts_office_reference = request.form.get("accounts_office_reference", "").strip() or None
        org.charity_number = request.form.get("charity_number", "").strip() or None
        org.employment_allowance_claimed = bool(request.form.get("employment_allowance_claimed"))
        db.session.commit()
        flash("UK HMRC employer settings saved.", "success")
        return redirect(url_for("payroll.uk_employer_settings"))
    return render_template("payroll/uk_settings.html", org=org, ea_cap=EMPLOYMENT_ALLOWANCE_ANNUAL)


# ---------------------------------------------------------------------------
# Employees
# ---------------------------------------------------------------------------

@payroll_bp.route("/employees")
@login_required
def employees_list():
    employees = Employee.query.filter_by(organization_id=current_user.organization_id).order_by(Employee.full_name).all()
    return render_template("payroll/employees.html", employees=employees)


@payroll_bp.route("/employees/new", methods=["GET", "POST"])
@login_required
def employee_new():
    org = current_user.organization
    all_projects = Project.query.filter_by(organization_id=current_user.organization_id, active=True).order_by(Project.name).all()
    if request.method == "POST":
        dob_raw = request.form.get("date_of_birth") or None
        start_raw = request.form.get("start_date") or None
        e = Employee(
            organization_id=current_user.organization_id,
            staff_id=request.form.get("staff_id", "").strip(),
            full_name=request.form["full_name"].strip(),
            role_title=request.form.get("role_title", "").strip(),
            project_id=_parse_uuid(request.form.get("project_id")),
            basic_salary=float(request.form.get("basic_salary") or 0),
            housing_allowance=0.0 if org.is_uk else float(request.form.get("housing_allowance") or 0),
            transport_allowance=0.0 if org.is_uk else float(request.form.get("transport_allowance") or 0),
            other_allowance=float(request.form.get("other_allowance") or 0),
            pension_opt_in=bool(request.form.get("pension_opt_in")),
            nhf_opt_in=False if org.is_uk else bool(request.form.get("nhf_opt_in")),
            annual_rent=0.0 if org.is_uk else float(request.form.get("annual_rent") or 0),
            start_date=datetime.strptime(start_raw, "%Y-%m-%d").date() if start_raw else None,
            # UK PAYE fields
            ni_number=(request.form.get("ni_number") or "").strip().upper() or None,
            tax_code=(request.form.get("tax_code") or "1257L").strip().upper(),
            tax_basis=request.form.get("tax_basis") or "cumulative",
            ni_category=(request.form.get("ni_category") or "A").strip().upper(),
            student_loan_plan=(request.form.get("student_loan_plan") or "").strip() or None,
            postgrad_loan=bool(request.form.get("postgrad_loan")),
            pension_employee_pct=_parse_float_opt(request.form.get("pension_employee_pct")),
            pension_employer_pct=_parse_float_opt(request.form.get("pension_employer_pct")),
            uk_pension_basis=request.form.get("uk_pension_basis") or "qualifying",
            uk_pension_tax_method=request.form.get("uk_pension_tax_method") or "net_pay",
            date_of_birth=datetime.strptime(dob_raw, "%Y-%m-%d").date() if dob_raw else None,
        )
        db.session.add(e)
        db.session.commit()
        flash("Employee added.", "success")
        return redirect(url_for("payroll.employees_list"))
    return render_template(
        "payroll/employee_form.html",
        projects=all_projects,
        today=date.today().isoformat(),
        ni_categories=NI_CATEGORIES,
        student_loan_plans=STUDENT_LOAN_PLANS,
        default_uk_emp_pct=DEFAULT_UK_PENSION_EMPLOYEE_PCT,
        default_uk_er_pct=DEFAULT_UK_PENSION_EMPLOYER_PCT,
    )


@payroll_bp.route("/employees/<uuid:employee_id>/toggle", methods=["POST"])
@login_required
@admin_required
def employee_toggle(employee_id):
    e = Employee.query.filter_by(id=employee_id).first_or_404()
    e.active = not e.active
    db.session.commit()
    flash(f"{e.full_name} {'activated' if e.active else 'deactivated'}.", "success")
    return redirect(url_for("payroll.employees_list"))


@payroll_bp.route("/employees/<uuid:employee_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def employee_edit(employee_id):
    org = current_user.organization
    e = Employee.query.filter_by(id=employee_id).first_or_404()
    all_projects = Project.query.filter_by(active=True).order_by(Project.name).all()
    if request.method == "POST":
        e.staff_id = request.form.get("staff_id", "").strip()
        e.full_name = request.form["full_name"].strip()
        e.role_title = request.form.get("role_title", "").strip()
        e.project_id = _parse_uuid(request.form.get("project_id"))
        e.basic_salary = float(request.form.get("basic_salary") or 0)
        e.other_allowance = float(request.form.get("other_allowance") or 0)
        e.pension_opt_in = bool(request.form.get("pension_opt_in"))
        start_date = request.form.get("start_date") or None
        e.start_date = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else None

        if org.is_uk:
            dob_raw = request.form.get("date_of_birth") or None
            e.ni_number = (request.form.get("ni_number") or "").strip().upper() or None
            e.tax_code = (request.form.get("tax_code") or "1257L").strip().upper()
            e.tax_basis = request.form.get("tax_basis") or "cumulative"
            e.ni_category = (request.form.get("ni_category") or "A").strip().upper()
            e.student_loan_plan = (request.form.get("student_loan_plan") or "").strip() or None
            e.postgrad_loan = bool(request.form.get("postgrad_loan"))
            e.pension_employee_pct = _parse_float_opt(request.form.get("pension_employee_pct"))
            e.pension_employer_pct = _parse_float_opt(request.form.get("pension_employer_pct"))
            e.uk_pension_basis = request.form.get("uk_pension_basis") or "qualifying"
            e.uk_pension_tax_method = request.form.get("uk_pension_tax_method") or "net_pay"
            e.date_of_birth = datetime.strptime(dob_raw, "%Y-%m-%d").date() if dob_raw else None
        else:
            e.housing_allowance = float(request.form.get("housing_allowance") or 0)
            e.transport_allowance = float(request.form.get("transport_allowance") or 0)
            e.nhf_opt_in = bool(request.form.get("nhf_opt_in"))
            e.annual_rent = float(request.form.get("annual_rent") or 0)

        db.session.commit()
        flash(f"{e.full_name} updated. Note: this does not change payslips already generated for past runs.", "success")
        return redirect(url_for("payroll.employees_list"))
    return render_template(
        "payroll/employee_form.html",
        employee=e,
        projects=all_projects,
        today=e.start_date.isoformat() if e.start_date else date.today().isoformat(),
        ni_categories=NI_CATEGORIES,
        student_loan_plans=STUDENT_LOAN_PLANS,
        default_uk_emp_pct=DEFAULT_UK_PENSION_EMPLOYEE_PCT,
        default_uk_er_pct=DEFAULT_UK_PENSION_EMPLOYER_PCT,
    )


# ---------------------------------------------------------------------------
# Payroll runs
# ---------------------------------------------------------------------------

@payroll_bp.route("/payroll")
@login_required
def payroll_runs():
    runs = PayrollRun.query.order_by(PayrollRun.period_year.desc(), PayrollRun.period_month.desc()).all()
    return render_template("payroll/payroll_runs.html", runs=runs)


@payroll_bp.route("/payroll/new", methods=["GET", "POST"])
@login_required
def payroll_new():
    org = current_user.organization
    if request.method == "POST":
        month = int(request.form["month"])
        year = int(request.form["year"])
        existing = PayrollRun.query.filter_by(
            organization_id=current_user.organization_id, period_month=month, period_year=year
        ).first()
        if existing:
            flash("A payroll run for that period already exists.", "error")
            return redirect(url_for("payroll.payroll_detail", run_id=existing.id))

        pay_date_raw = request.form.get("pay_date") or None
        pay_date = datetime.strptime(pay_date_raw, "%Y-%m-%d").date() if pay_date_raw else date(year, month, 28)
        tax_year, tax_month = uk_tax_year_and_month(year, month, pay_date=pay_date) if org.is_uk else (None, None)

        run = PayrollRun(
            organization_id=current_user.organization_id,
            period_month=month,
            period_year=year,
            status="draft",
            tax_year=tax_year,
            tax_month=tax_month,
            pay_date=pay_date,
        )
        db.session.add(run)
        db.session.flush()

        total_er_ni = 0.0
        for emp in Employee.query.filter_by(organization_id=current_user.organization_id, active=True).all():
            prior_ytd = _employee_prior_ytd(emp.id, tax_year, tax_month) if org.is_uk else None
            calc = emp.calc_payslip(
                country=org.country,
                tax_month=tax_month or 1,
                prior_ytd=prior_ytd,
            )
            total_er_ni += calc.get("employer_ni", 0.0)
            db.session.add(Payslip(
                organization_id=current_user.organization_id,
                run_id=run.id,
                employee_id=emp.id,
                project_id=emp.project_id,
                gross=calc["gross"],
                pension_employee=calc["pension_employee"],
                pension_employer=calc["pension_employer"],
                nhf=calc["nhf"],
                paye=calc["paye"],
                net_pay=calc["net_pay"],
                employee_ni=calc.get("employee_ni", 0.0),
                employer_ni=calc.get("employer_ni", 0.0),
                student_loan=calc.get("student_loan", 0.0),
                postgrad_loan_deduction=calc.get("postgrad_loan_deduction", 0.0),
                tax_code_used=calc.get("tax_code_used"),
                ni_category_used=calc.get("ni_category_used"),
                taxable_pay=calc.get("taxable_pay", 0.0),
                ytd_gross=calc.get("ytd_gross", 0.0),
                ytd_tax=calc.get("ytd_tax", 0.0),
                ytd_employee_ni=calc.get("ytd_employee_ni", 0.0),
                ytd_employer_ni=calc.get("ytd_employer_ni", 0.0),
                ytd_pension_employee=calc.get("ytd_pension_employee", 0.0),
                ytd_student_loan=calc.get("ytd_student_loan", 0.0),
            ))

        if org.is_uk:
            run.employment_allowance_used = _compute_run_employment_allowance(org, tax_year, total_er_ni)

        db.session.commit()
        flash("Draft payroll run generated. Review and post it below.", "success")
        return redirect(url_for("payroll.payroll_detail", run_id=run.id))

    today = date.today()
    default_pay_date = date(today.year, today.month, 28).isoformat()
    return render_template("payroll/payroll_new.html", month=today.month, year=today.year, default_pay_date=default_pay_date)


@payroll_bp.route("/payroll/<uuid:run_id>")
@login_required
def payroll_detail(run_id):
    run = PayrollRun.query.filter_by(id=run_id).first_or_404()
    bank_accounts = Account.query.filter_by(is_cash_or_bank=True, active=True).order_by(Account.code).all()
    return render_template("payroll/payroll_detail.html", run=run, totals=run.totals, bank_accounts=bank_accounts,
                           org=current_user.organization)


@payroll_bp.route("/payroll/<uuid:run_id>/payslip/<uuid:payslip_id>/bonus", methods=["POST"])
@login_required
def payroll_edit_bonus(run_id, payslip_id):
    org = current_user.organization
    run = PayrollRun.query.filter_by(id=run_id).first_or_404()
    if run.status != "draft":
        flash("This run is already posted and can no longer be edited.", "error")
        return redirect(url_for("payroll.payroll_detail", run_id=run_id))
    payslip = Payslip.query.filter_by(id=payslip_id, run_id=run_id).first_or_404()
    bonus = float(request.form.get("bonus") or 0)

    prior_ytd = _employee_prior_ytd(payslip.employee_id, run.tax_year, run.tax_month, exclude_run_id=run.id) if org.is_uk else None
    calc = payslip.employee.calc_payslip(
        bonus=bonus,
        country=org.country,
        tax_month=run.tax_month or 1,
        prior_ytd=prior_ytd,
    )
    payslip.bonus = bonus
    payslip.gross = calc["gross"]
    payslip.pension_employee = calc["pension_employee"]
    payslip.pension_employer = calc["pension_employer"]
    payslip.nhf = calc["nhf"]
    payslip.paye = calc["paye"]
    payslip.net_pay = calc["net_pay"]
    payslip.employee_ni = calc.get("employee_ni", 0.0)
    payslip.employer_ni = calc.get("employer_ni", 0.0)
    payslip.student_loan = calc.get("student_loan", 0.0)
    payslip.postgrad_loan_deduction = calc.get("postgrad_loan_deduction", 0.0)
    payslip.tax_code_used = calc.get("tax_code_used")
    payslip.ni_category_used = calc.get("ni_category_used")
    payslip.taxable_pay = calc.get("taxable_pay", 0.0)
    payslip.ytd_gross = calc.get("ytd_gross", 0.0)
    payslip.ytd_tax = calc.get("ytd_tax", 0.0)
    payslip.ytd_employee_ni = calc.get("ytd_employee_ni", 0.0)
    payslip.ytd_employer_ni = calc.get("ytd_employer_ni", 0.0)
    payslip.ytd_pension_employee = calc.get("ytd_pension_employee", 0.0)
    payslip.ytd_student_loan = calc.get("ytd_student_loan", 0.0)

    if org.is_uk:
        db.session.flush()
        total_er_ni = sum(p.employer_ni or 0.0 for p in run.payslips)
        run.employment_allowance_used = _compute_run_employment_allowance(
            org, run.tax_year, total_er_ni, exclude_run_id=run.id
        )

    db.session.commit()
    return redirect(url_for("payroll.payroll_detail", run_id=run_id))


@payroll_bp.route("/payroll/<uuid:run_id>/payslip/<uuid:payslip_id>/pdf")
@login_required
def payslip_pdf(run_id, payslip_id):
    run = PayrollRun.query.filter_by(id=run_id).first_or_404()
    payslip = Payslip.query.filter_by(id=payslip_id, run_id=run_id).first_or_404()
    pdf_buf = generate_payslip_pdf(payslip, run, org=current_user.organization)
    filename = f"Payslip-{payslip.employee.full_name.replace(' ', '-')}-{run.period_year}-{run.period_month:02d}.pdf"
    return send_file(pdf_buf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@payroll_bp.route("/payroll/<uuid:run_id>/hmrc-p32.pdf")
@login_required
def hmrc_p32_pdf(run_id):
    org = current_user.organization
    if not org.is_uk:
        flash("HMRC P32 summary is only available for United Kingdom organisations.", "error")
        return redirect(url_for("payroll.payroll_detail", run_id=run_id))
    run = PayrollRun.query.filter_by(id=run_id).first_or_404()
    pdf_buf = generate_hmrc_p32_pdf(run, org)
    filename = f"HMRC-P32-{run.period_year}-{run.period_month:02d}.pdf"
    return send_file(pdf_buf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@payroll_bp.route("/payroll/<uuid:run_id>/hmrc-fps.csv")
@login_required
def hmrc_fps_csv(run_id):
    org = current_user.organization
    if not org.is_uk:
        flash("HMRC RTI FPS export is only available for United Kingdom organisations.", "error")
        return redirect(url_for("payroll.payroll_detail", run_id=run_id))
    run = PayrollRun.query.filter_by(id=run_id).first_or_404()

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "Employer_Name", "PAYE_Reference", "Accounts_Office_Ref",
        "Tax_Year", "Tax_Month", "Pay_Date",
        "Staff_ID", "Employee_Name", "NI_Number", "Date_of_Birth",
        "Tax_Code", "Tax_Basis", "NI_Category",
        "Gross_Pay_GBP", "Taxable_Pay_GBP", "Income_Tax_GBP",
        "Employee_NI_GBP", "Employer_NI_GBP",
        "Employee_Pension_GBP", "Employer_Pension_GBP",
        "Student_Loan_Plan", "Student_Loan_GBP", "Postgrad_Loan_GBP",
        "Net_Pay_GBP",
        "YTD_Gross_GBP", "YTD_Tax_GBP", "YTD_Employee_NI_GBP",
        "YTD_Employer_NI_GBP", "YTD_Pension_Emp_GBP", "YTD_Student_Loan_GBP",
    ])
    pay_date_str = run.pay_date.isoformat() if run.pay_date else date(run.period_year, run.period_month, 28).isoformat()
    for p in run.payslips:
        emp = p.employee
        writer.writerow([
            org.name,
            org.paye_reference or "",
            org.accounts_office_reference or "",
            run.tax_year or "",
            run.tax_month or "",
            pay_date_str,
            emp.staff_id or "",
            emp.full_name,
            emp.ni_number or "",
            emp.date_of_birth.isoformat() if emp.date_of_birth else "",
            p.tax_code_used or emp.tax_code or "1257L",
            emp.tax_basis or "cumulative",
            p.ni_category_used or emp.ni_category or "A",
            f"{p.gross:.2f}",
            f"{(p.taxable_pay or 0.0):.2f}",
            f"{p.paye:.2f}",
            f"{(p.employee_ni or 0.0):.2f}",
            f"{(p.employer_ni or 0.0):.2f}",
            f"{p.pension_employee:.2f}",
            f"{p.pension_employer:.2f}",
            emp.student_loan_plan or "",
            f"{(p.student_loan or 0.0):.2f}",
            f"{(p.postgrad_loan_deduction or 0.0):.2f}",
            f"{p.net_pay:.2f}",
            f"{(p.ytd_gross or p.gross):.2f}",
            f"{(p.ytd_tax or p.paye):.2f}",
            f"{(p.ytd_employee_ni or p.employee_ni or 0.0):.2f}",
            f"{(p.ytd_employer_ni or p.employer_ni or 0.0):.2f}",
            f"{(p.ytd_pension_employee or p.pension_employee):.2f}",
            f"{(p.ytd_student_loan or ((p.student_loan or 0.0) + (p.postgrad_loan_deduction or 0.0))):.2f}",
        ])

    filename = f"HMRC-RTI-FPS-{run.period_year}-{run.period_month:02d}.csv"
    return Response(
        out.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@payroll_bp.route("/payroll/<uuid:run_id>/post", methods=["POST"])
@login_required
def payroll_post(run_id):
    org = current_user.organization
    base_cur = org.currency_code
    run = PayrollRun.query.filter_by(id=run_id).first_or_404()
    if run.status == "posted":
        flash("This run has already been posted.", "error")
        return redirect(url_for("payroll.payroll_detail", run_id=run_id))
    if not run.payslips:
        flash("Nothing to post — this run has no payslips.", "error")
        return redirect(url_for("payroll.payroll_detail", run_id=run_id))

    bank_acc_id = _parse_uuid(request.form.get("bank_account_id"))
    bank_acc = Account.query.filter_by(organization_id=current_user.organization_id, id=bank_acc_id).first() if bank_acc_id else None
    if not bank_acc or not bank_acc.is_cash_or_bank:
        flash("Choose which bank account salaries are paid from.", "error")
        return redirect(url_for("payroll.payroll_detail", run_id=run_id))

    rate = 1.0
    if bank_acc.currency != base_cur:
        rate = request.form.get("exchange_rate", type=float) or 0
        if rate <= 0:
            flash(f"Enter the {org.currency_name} exchange rate for {bank_acc.name} ({bank_acc.currency}) to post this run.", "error")
            return redirect(url_for("payroll.payroll_detail", run_id=run_id))

    org_id = current_user.organization_id
    salaries_acc = Account.query.filter_by(organization_id=org_id, code="5000").first()
    employer_ni_exp = Account.query.filter_by(organization_id=org_id, code="5010").first()
    employer_pension_exp = Account.query.filter_by(organization_id=org_id, code="5020").first()
    paye_payable = Account.query.filter_by(organization_id=org_id, code="2200").first()
    pension_payable = Account.query.filter_by(organization_id=org_id, code="2210").first()
    nhf_payable = Account.query.filter_by(organization_id=org_id, code="2220").first()
    student_loan_payable = Account.query.filter_by(organization_id=org_id, code="2225").first()

    lines = []
    t = run.totals

    if org.is_uk:
        # Refresh Employment Allowance right before posting so sequential runs stay accurate
        ea_used = _compute_run_employment_allowance(org, run.tax_year, t["employer_ni"], exclude_run_id=run.id)
        run.employment_allowance_used = ea_used
        t = run.totals

        for p in run.payslips:
            lines.append(JournalLine(
                organization_id=org_id, account_id=salaries_acc.id, project_id=p.project_id,
                debit=p.gross, credit=0, description=f"Gross pay: {p.employee.full_name}",
            ))
            if p.employer_ni and employer_ni_exp:
                lines.append(JournalLine(
                    organization_id=org_id, account_id=employer_ni_exp.id, project_id=p.project_id,
                    debit=p.employer_ni, credit=0, description=f"Employer NI: {p.employee.full_name}",
                ))
            if p.pension_employer and employer_pension_exp:
                lines.append(JournalLine(
                    organization_id=org_id, account_id=employer_pension_exp.id, project_id=p.project_id,
                    debit=p.pension_employer, credit=0, description=f"Employer pension: {p.employee.full_name}",
                ))

        if t["employment_allowance_used"] and employer_ni_exp:
            lines.append(JournalLine(
                organization_id=org_id, account_id=employer_ni_exp.id, debit=0,
                credit=t["employment_allowance_used"],
                description=f"HMRC Employment Allowance offset — {run.label}",
            ))

        bank_native_amount = (t["net_pay"] / rate) if rate else t["net_pay"]
        lines.append(JournalLine(
            organization_id=org_id, account_id=bank_acc.id, debit=0, credit=bank_native_amount,
            exchange_rate=rate, description="Net salaries paid",
        ))

        hmrc_tax_and_ni = round(t["paye"] + t["employee_ni"] + t["net_employer_ni"], 2)
        if not student_loan_payable:
            hmrc_tax_and_ni = round(hmrc_tax_and_ni + t["total_student_loans"], 2)

        if hmrc_tax_and_ni > 0:
            lines.append(JournalLine(
                organization_id=org_id, account_id=paye_payable.id, debit=0, credit=hmrc_tax_and_ni,
                description=f"HMRC PAYE & NI — {run.label}",
            ))
        elif hmrc_tax_and_ni < 0:
            # Rare cumulative PAYE refund exceeding NI
            lines.append(JournalLine(
                organization_id=org_id, account_id=paye_payable.id, debit=abs(hmrc_tax_and_ni), credit=0,
                description=f"HMRC PAYE net refund — {run.label}",
            ))

        if t["total_student_loans"] and student_loan_payable:
            lines.append(JournalLine(
                organization_id=org_id, account_id=student_loan_payable.id, debit=0,
                credit=t["total_student_loans"],
                description=f"Student & Postgrad Loans — {run.label}",
            ))

        total_pension = round(t["pension_employee"] + t["pension_employer"], 2)
        if total_pension:
            lines.append(JournalLine(
                organization_id=org_id, account_id=pension_payable.id, debit=0,
                credit=total_pension, description=f"Workplace Pension — {run.label}",
            ))
    else:
        for p in run.payslips:
            lines.append(JournalLine(organization_id=org_id, account_id=salaries_acc.id, project_id=p.project_id,
                                      debit=p.gross, credit=0, description=f"Gross pay: {p.employee.full_name}"))
            if p.pension_employer:
                lines.append(JournalLine(organization_id=org_id, account_id=employer_pension_exp.id, project_id=p.project_id,
                                          debit=p.pension_employer, credit=0,
                                          description=f"Employer pension: {p.employee.full_name}"))
        # Net pay is always computed in org base currency, so the bank line's native
        # amount is net_pay / rate -- same unrounded-intermediate rule as elsewhere.
        bank_native_amount = (t["net_pay"] / rate) if rate else t["net_pay"]
        lines.append(JournalLine(organization_id=org_id, account_id=bank_acc.id, debit=0, credit=bank_native_amount,
                                  exchange_rate=rate, description="Net salaries paid"))
        if t["paye"]:
            lines.append(JournalLine(organization_id=org_id, account_id=paye_payable.id, debit=0, credit=t["paye"],
                                      description=f"PAYE — {run.label}"))
        if t["pension_employee"] + t["pension_employer"]:
            lines.append(JournalLine(organization_id=org_id, account_id=pension_payable.id, debit=0,
                                      credit=t["pension_employee"] + t["pension_employer"],
                                      description=f"Pension — {run.label}"))
        if t["nhf"]:
            lines.append(JournalLine(organization_id=org_id, account_id=nhf_payable.id, debit=0, credit=t["nhf"],
                                      description=f"NHF — {run.label}"))

    entry_date = run.pay_date or date(run.period_year, run.period_month, 28)
    lock_err = org.period_lock_error(entry_date)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("payroll.payroll_detail", run_id=run_id))
    entry = JournalEntry(organization_id=org_id, entry_date=entry_date,
                          memo=f"Payroll — {run.label}",
                          source="payroll", created_by=current_user.id, lines=lines)
    db.session.add(entry)
    db.session.flush()
    run.journal_entry_id = entry.id
    run.bank_account_id = bank_acc.id
    run.exchange_rate = rate
    run.status = "posted"
    record_audit(
        "Payroll", "payroll_posted",
        entity_type="PayrollRun", entity_id=run.id, entity_label=run.label,
        details=f"Posted payroll run {run.label} ({len(run.payslips)} payslips, gross {t['gross']:,.2f}, net {t['net_pay']:,.2f}) from {bank_acc.code} {bank_acc.name}.",
    )
    db.session.commit()
    flash(f"Payroll for {run.label} posted to the journal.", "success")
    od_warn = bank_overdraft_warning(bank_acc)
    if od_warn:
        flash(od_warn, "warning")
    return redirect(url_for("payroll.payroll_detail", run_id=run_id))


@payroll_bp.route("/reports/payroll-summary")
@login_required
def report_payroll_summary():
    runs = PayrollRun.query.filter_by(organization_id=current_user.organization_id, status="posted").order_by(PayrollRun.period_year, PayrollRun.period_month).all()
    return render_template("payroll/report_payroll_summary.html", runs=runs)


@payroll_bp.route("/reports/payroll-summary/export/<fmt>")
@login_required
def report_payroll_summary_export(fmt):
    from app.reports.pdf_export import generate_report_pdf
    from app.reports.excel_export import generate_report_excel

    org = current_user.organization
    cur = org.currency_code
    runs = PayrollRun.query.filter_by(organization_id=org.id, status="posted").order_by(PayrollRun.period_year, PayrollRun.period_month).all()
    subtitle = f"Posted Payroll Runs — As of {date.today().strftime('%d %b %Y')}"

    if org.is_uk:
        headers = ["Period", f"Gross ({cur})", "PAYE Tax", "Emp. NI", "Er. NI (Net)", "Pension (Emp.)", "Pension (Er.)", "Student Loans", "HMRC Total", f"Net Pay ({cur})"]
        out_rows = []
        sums = [0.0] * 9
        for r in runs:
            t = r.totals
            vals = [t["gross"], t["paye"], t["employee_ni"], t["net_employer_ni"],
                    t["pension_employee"], t["pension_employer"], t["total_student_loans"],
                    t["hmrc_total_due"], t["net_pay"]]
            for i, v in enumerate(vals):
                sums[i] += v
            label = f"{r.label} ({r.tax_year} M{r.tax_month})" if r.tax_year else r.label
            out_rows.append([label] + [round(v, 2) for v in vals])
        totals_row = ["Total"] + [round(v, 2) for v in sums]
        num_cols = set(range(1, 10))
    else:
        headers = ["Period", f"Gross ({cur})", "Pension (Emp.)", "Pension (Er.)", "NHF", "PAYE", f"Net Pay ({cur})"]
        out_rows = []
        sums = [0.0] * 6
        for r in runs:
            t = r.totals
            vals = [t["gross"], t["pension_employee"], t["pension_employer"], t["nhf"], t["paye"], t["net_pay"]]
            for i, v in enumerate(vals):
                sums[i] += v
            out_rows.append([r.label] + [round(v, 2) for v in vals])
        totals_row = ["Total"] + [round(v, 2) for v in sums]
        num_cols = set(range(1, 7))

    if fmt == "pdf":
        orientation = request.args.get("orientation", "").strip().lower() or "landscape"
        pdf_rows = [[r[0]] + [f"{v:,.2f}" for v in r[1:]] for r in out_rows]
        pdf_totals = [totals_row[0]] + [f"{v:,.2f}" for v in totals_row[1:]]
        buf = generate_report_pdf("Payroll Summary", subtitle, headers, pdf_rows, pdf_totals,
                                  org_name=org.name, orientation=orientation)
        return send_file(buf, mimetype="application/pdf", as_attachment=True,
                         download_name=f"payroll-summary-{date.today().isoformat()}.pdf")
    if fmt == "xlsx":
        buf = generate_report_excel("Payroll Summary", subtitle, headers, out_rows, totals_row,
                                    numeric_columns=num_cols, org_name=org.name)
        return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         as_attachment=True, download_name=f"payroll-summary-{date.today().isoformat()}.xlsx")
    flash("Unknown export format.", "error")
    return redirect(url_for("payroll.report_payroll_summary"))


@payroll_bp.before_request
def _require_payroll_plan():
    from flask import flash, redirect, request, url_for
    from app.billing.access import plan_has_feature
    from app.models.tenant import Organization
    if not current_user.is_authenticated:
        return None  # login_required handles this
    org = Organization.query.get(current_user.organization_id)
    if org is None or plan_has_feature(org, "payroll"):
        return None
    creating = (request.endpoint or "").endswith((".employee_new", ".payroll_new"))
    if request.method not in ("GET", "HEAD") or creating:
        flash("Payroll is included in the Organisation plan. Upgrade to add "
              "employees or run payroll.", "error")
        return redirect(url_for("billing.billing_page"))
    return None
