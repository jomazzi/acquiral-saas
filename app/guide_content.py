"""Single source of truth for the Acquiral Illustrated User Guide,
PDF Instruction Manual, and Narrated HD Video Walkthrough."""

GUIDE_CHAPTERS = [
    {
        "id": "getting-started",
        "number": "01",
        "eyebrow": "Getting Started",
        "title": "Welcome to Acquiral & Dashboard Overview",
        "summary": (
            "Acquiral is a cloud accounting, invoicing, statutory payroll, and governance platform "
            "built for both SMEs (Businesses) and NGOs / Charities in Nigeria (NGN) and the United Kingdom (GBP)."
        ),
        "steps": [
            "Register your workspace at /signup by choosing your Country (Nigeria or United Kingdom) and Organisation Type (SME / Business or NGO / Charity).",
            "Confirm your email address using the verification link sent to your inbox — your 14-day free trial starts immediately with a pre-configured Chart of Accounts.",
            "Sign in to your Dashboard to monitor real-time Cash & Bank balances, Total Income vs Expense, Accounts Receivable vs Payable, and Cash Position Trends.",
            "Check the top dashboard badge anytime to confirm your Organisation Name, Jurisdiction Plan (Nigeria NGN or UK GBP), and Mode (SME or NGO).",
        ],
        "tip": "Admins can switch between NGO and SME terminology anytime under Governance & Backup without losing any accounting records.",
        "image": "01_dashboard.png",
        "caption": "Figure 1: Acquiral Executive Dashboard showing live Cash & Bank balances, KPIs, Income vs Expense, and Cash Position trends.",
        "narration": (
            "Welcome to Acquiral — your all-in-one cloud accounting, invoicing, statutory payroll, and audit governance platform "
            "for SMEs and NGOs in the United Kingdom and Nigeria. "
            "When you sign in, your executive dashboard gives you an instant view of Cash and Bank balances, "
            "Income versus Expenses, Receivables, Payables, and live six-month cash trends."
        ),
    },
    {
        "id": "chart-of-accounts",
        "number": "02",
        "eyebrow": "Core Ledger",
        "title": "Chart of Accounts & Multi-Currency Banking",
        "summary": (
            "Your Chart of Accounts organizes every financial transaction into Assets, Liabilities, Equity, Income, and Expenses — "
            "pre-seeded automatically for UK or Nigerian standards."
        ),
        "steps": [
            "Open Accounts from the left sidebar to view all active ledger codes, types, currencies, and current balances.",
            "Click + New Account to add extra Bank Accounts (e.g., USD, EUR, or GBP domiciliary accounts), Revenue streams, or Expense categories.",
            "UK organisations can hold accounts in GBP, USD, and EUR (no Naira); Nigerian organisations support NGN, USD, GBP, and EUR.",
            "Acquiral automatically prevents duplicate account codes and suggests the next available sequential code for you.",
        ],
        "tip": "Mark any bank or petty cash ledger as 'Cash or Bank Account' so it appears automatically in Invoice Payments, Bill Payments, and Bank Reconciliation.",
        "image": "02_accounts.png",
        "caption": "Figure 2: Chart of Accounts showing account codes, categories, currencies, and real-time balances.",
        "narration": (
            "Next is your Chart of Accounts. Acquiral pre-loads a complete set of Asset, Liability, Equity, Income, and Expense accounts "
            "tailored to your country and organisation type. You can add multi-currency bank accounts at any time, "
            "and Acquiral automatically guards against duplicate codes."
        ),
    },
    {
        "id": "journal-entries",
        "number": "03",
        "eyebrow": "Core Ledger",
        "title": "Double-Entry Journal & Supporting Documents",
        "summary": (
            "Every automated action in Acquiral posts a balanced double-entry journal, and accountants can also post manual adjustments, "
            "opening balances, or currency conversions directly."
        ),
        "steps": [
            "Go to Journal and click + New Entry to record opening balances, owner capital injections, accruals, or manual transfers.",
            "Add two or more lines selecting Account, optional Job / Cost Centre (or Project & Fund for NGOs), Description, Debit, and Credit.",
            "For foreign-currency bank accounts, enter the actual bank exchange rate — Acquiral converts to your base currency live and confirms 'Balanced ✓'.",
            "After posting, attach scanned receipts, bank slips, or contracts (PDF, JPG, PNG, Excel) directly to any journal entry for auditors.",
        ],
        "tip": "Acquiral blocks any unbalanced entry and protects closed financial periods automatically once an Admin sets a Period Lock.",
        "image": "03_journal.png",
        "caption": "Figure 3: New Journal Entry form with live debit/credit balance check and multi-currency exchange rate conversion.",
        "narration": (
            "Under Journal, every entry enforces strict double-entry balance so debits always equal credits. "
            "Foreign-currency lines automatically calculate your base currency equivalent, and you can attach scanned receipts "
            "or PDFs to any entry for a complete audit trail."
        ),
    },
    {
        "id": "catalog-and-quotes",
        "number": "04",
        "eyebrow": "Sales & Revenue",
        "title": "Products & Services Catalog and Quotes",
        "summary": (
            "Build a reusable catalog of your standard products and services, then prepare branded Quotes and convert accepted proposals into Invoices in one click."
        ),
        "steps": [
            "Open Products & Services (/catalog) to store item names, SKUs, units (e.g., hours, pcs, months), sale prices, cost prices, and default VAT rates.",
            "Open Quotes (/quotes) and click + New Quote. Select a customer and pick items from the Catalog dropdown to auto-fill descriptions, units, and prices.",
            "Download a branded Quote PDF featuring your company logo and colors to email to your client.",
            "Track quote status (Draft → Sent → Accepted / Declined), then click Convert to Invoice to copy all lines and VAT into a ready-to-send Invoice.",
        ],
        "tip": "Quotes never touch your General Ledger until you convert them to an Invoice and click Send & Post.",
        "image": "04_catalog.png",
        "caption": "Figure 4: Products & Services Catalog with standard sale prices, cost prices, units, and default VAT rates.",
        "image_extra": "05_quotes.png",
        "caption_extra": "Figure 5: Quotes & Estimates dashboard showing status badges and one-click conversion to Invoice.",
        "narration": (
            "For commercial sales, start in your Products and Services catalog to store standard prices, units, and VAT rates. "
            "Then open Quotes to send branded proposals to clients. Once accepted, click Convert to Invoice to copy every line item "
            "into a draft invoice in one click."
        ),
    },
    {
        "id": "invoices-and-credit-notes",
        "number": "05",
        "eyebrow": "Sales & Revenue",
        "title": "Invoices, Partial Payments, Credit Notes & Statements",
        "summary": (
            "Manage the full quote-to-cash lifecycle: send invoices, record multi-tranche partial payments, issue reversing credit notes, and send Customer Statements."
        ),
        "steps": [
            "Open Invoices (/invoices) and click + New Invoice (or convert a Quote). Review the draft, then click Send & Post to Journal to book Accounts Receivable and VAT.",
            "When a customer pays in full or in instalments, open the invoice, enter the exact Amount Received, Payment Date, Bank Account, and Reference, then click Record Payment.",
            "Invoices with remaining balances display a Partially Paid badge, full Payment History, and live Balance Due.",
            "Need to grant a discount or process a return on a posted invoice? Click Issue Credit Note — Acquiral posts the reversing Income, VAT, and AR entry cleanly.",
            "From Customers, click Statement next to any customer to view their running ledger and download a branded Customer Statement PDF.",
        ],
        "tip": "Check the Overdue badges on Invoices or open AR Aging to see exactly which clients are 30, 60, or 90+ days past due.",
        "image": "06_invoices.png",
        "caption": "Figure 6: Invoices list showing Total, Balance Due, Partial Payment status, and quick link to AR Aging.",
        "narration": (
            "In Invoices, send your draft to post Accounts Receivable and VAT automatically. "
            "Record full or partial instalment payments directly into your bank account, issue reversing Credit Notes for adjustments, "
            "and download branded Customer Statements whenever a client requests their account history."
        ),
    },
    {
        "id": "recurring-billing",
        "number": "06",
        "eyebrow": "Automation",
        "title": "Recurring Invoices & Recurring Bills",
        "summary": (
            "Put monthly retainers, SaaS subscriptions, office rent, and regular supplier charges on autopilot."
        ),
        "steps": [
            "Open Recurring (/recurring) from the sidebar and click + New Recurring Schedule.",
            "Choose Customer Invoice or Vendor Bill, select the frequency (Weekly, Monthly, Quarterly, or Annually), set the Next Run Date and Payment Terms.",
            "Tick Auto-post to Journal if you want generated documents posted immediately, or leave unchecked to review them as Drafts first.",
            "Click Run Due Schedules whenever items are due — Acquiral generates all due invoices/bills and automatically advances each Next Run Date.",
        ],
        "tip": "You can Pause or Resume any recurring schedule at any time without deleting its history.",
        "image": "07_recurring.png",
        "caption": "Figure 7: Recurring Invoices & Bills schedule manager with cadence tracking, Auto-Post badges, and one-click Run actions.",
        "narration": (
            "Save hours every month with Recurring Invoices and Bills. Set up weekly, monthly, quarterly, or annual schedules "
            "for retainers or rent, choose whether to save as Draft or Auto-Post to the journal, and run due schedules in a single click."
        ),
    },
    {
        "id": "vendors-bills-pos",
        "number": "07",
        "eyebrow": "Purchasing & Spend",
        "title": "Vendors, Supplier Bills & Purchase Orders",
        "summary": (
            "Track everyone you pay, enforce maker-checker spending approvals before purchasing, and settle supplier bills in full or partial payments."
        ),
        "steps": [
            "Open Vendors (/vendors) to store all supplier and contractor details, view bill counts, and download branded Vendor Account Statement PDFs.",
            "Open Bills (/bills) to enter incoming supplier invoices as Drafts, Approve them to post Expense and Accounts Payable, and record full or partial payments.",
            "For pre-spend control, open Purchase Orders (/purchase-orders). Staff prepare a PO, Finance Managers or Directors review and approve it (maker-checker blocks self-approval), and approved POs convert straight into Vendor Bills in one click.",
        ],
        "tip": "In NGO mode, Purchase Orders reserve grant budget automatically so teams can never overspend a restricted project.",
        "image": "08_vendors.png",
        "caption": "Figure 8: Vendors page with the 'Keep track of who you pay' quick guide, Add Vendor form, and one-click Vendor Statements.",
        "image_extra": "10_purchase_orders.png",
        "caption_extra": "Figure 9: Purchase Orders dashboard with commitment metrics, approval tabs, and maker-checker workflow tracking.",
        "narration": (
            "On the purchasing side, manage all suppliers under Vendors and enter supplier invoices under Bills with full or partial payments. "
            "For stronger spend controls, use Purchase Orders with built-in maker-checker approvals and one-click conversion to Vendor Bills."
        ),
    },
    {
        "id": "bank-reconciliation",
        "number": "08",
        "eyebrow": "Banking & Cash",
        "title": "Bank Statement Import & Reconciliation",
        "summary": (
            "Import real CSV, Excel (.xlsx), or PDF statements from Nigerian or UK banks and reconcile every line against your General Ledger."
        ),
        "steps": [
            "Open Bank Reconciliation (/banking/) to see every Cash & Bank account alongside its count of unmatched statement lines.",
            "Click Import Statement next to a bank account and upload your CSV, Excel, or PDF bank statement — Acquiral auto-detects Nigerian (Debit/Credit) and UK (Paid Out/Paid In) formats.",
            "Click Reconcile to match imported bank lines against existing journal entries or record missing bank charges, interest, or direct transfers on the spot.",
        ],
        "tip": "Reconciling monthly before locking your accounting period ensures your Statement of Cash Flows matches your real bank balance to the exact penny.",
        "image": "11_banking.png",
        "caption": "Figure 10: Bank Reconciliation hub showing multi-currency bank accounts, unmatched counts, and statement import controls.",
        "narration": (
            "Bank Reconciliation lets you upload CSV, Excel, or PDF statements from UK or Nigerian banks, "
            "match transactions against your ledger, and post unrecorded bank charges or deposits in seconds."
        ),
    },
    {
        "id": "payroll-and-assets",
        "number": "09",
        "eyebrow": "Team & Assets",
        "title": "Statutory Payroll (UK HMRC & Nigeria NTA) & Fixed Assets",
        "summary": (
            "Run compliant monthly payroll with automatic tax calculations and track company equipment with automated straight-line depreciation."
        ),
        "steps": [
            "Open Employees (/employees) and click + New Employee. UK orgs enter Tax Code (e.g., 1257L, S1257L), NI Category, Workplace Pension, and Student Loan Plan; Nigeria orgs enter Basic Salary, Allowances, Pension, and NHF.",
            "Open Payroll (/payroll) and create a monthly run — Acquiral calculates PAYE, National Insurance (or NHF), Pension, and Net Pay automatically, generates individual PDF payslips, and posts the balanced payroll journal.",
            "UK employers can export HMRC P32 Employer Payment Summary PDFs and RTI FPS CSV files directly from each payroll run.",
            "Open Assets (/assets) to register computers, vehicles, and furniture, post monthly straight-line depreciation in one click, and export your Asset Register.",
        ],
        "tip": "UK Admins can configure PAYE Reference, Accounts Office Reference, and Employment Allowance under HMRC Settings.",
        "image": "12_payroll.png",
        "caption": "Figure 11: Employees & Statutory Payroll module tailored automatically to UK HMRC 2026/27 or Nigeria Tax Act 2025.",
        "narration": (
            "Add your team under Employees to run compliant statutory payroll — supporting UK HMRC 2026-27 PAYE, National Insurance, "
            "Workplace Pension, P32 PDFs, and RTI FPS exports, as well as Nigeria Tax Act 2025 PAYE, Pension, and NHF."
        ),
    },
    {
        "id": "financial-reports",
        "number": "10",
        "eyebrow": "Reporting & Tax",
        "title": "Financial Statements, VAT Return & Aging Reports",
        "summary": (
            "Generate executive, auditor-ready financial reports with Portrait/Landscape printing, branded PDF downloads, and formatted Excel workbooks."
        ),
        "steps": [
            "Open Reports from the sidebar to access Trial Balance, Profit & Loss (Income Statement), By Job / Project, Statement of Financial Position, Statement of Cash Flows, VAT Return, AR Aging, AP Aging, Asset Register, and Payroll Summary.",
            "Statement of Financial Position compares current balances side-by-side with Prior Year figures and verifies Assets = Liabilities + Equity.",
            "Statement of Cash Flows (IAS 7 Direct Method) breaks cash into Operating, Investing, and Financing activities and displays a green 'Reconciled to GL Cash & Bank' verification badge.",
            "VAT Return generates a UK HMRC 9-Box MTD summary (for UK orgs) or a Nigeria FIRS 7.5% VAT Schedule (for Nigerian orgs) with a complete transaction breakdown.",
            "AR Aging and AP Aging group unpaid invoices and bills into Current, 1–30, 31–60, 61–90, and 90+ day overdue buckets.",
        ],
        "tip": "Use the split Print / Download PDF buttons on wide tables (like AR/AP Aging and Trial Balance) to export in Landscape A4.",
        "image": "13_balance_sheet.png",
        "caption": "Figure 12: Statement of Financial Position with Prior Year comparative columns and Landscape/Portrait PDF & Excel exports.",
        "image_extra": "15_vat_return.png",
        "caption_extra": "Figure 13: UK HMRC 9-Box MTD VAT Return Summary (Nigeria orgs automatically see the FIRS 7.5% VAT Schedule).",
        "narration": (
            "Under Reports, Acquiral delivers board-ready Financial Statements — including Statement of Financial Position, "
            "Profit and Loss, a GL-reconciled Statement of Cash Flows, UK HMRC 9-Box and Nigeria FIRS VAT Returns, "
            "plus AR and AP Aging reports — all exportable to Portrait or Landscape PDF and Excel."
        ),
    },
    {
        "id": "branding-and-theme",
        "number": "11",
        "eyebrow": "Customization",
        "title": "White-Label Branding, Logo Upload & Color Themes",
        "summary": (
            "Make Acquiral look and feel like your own organisation — upload your company logo and pick your brand color palette across the entire app and every PDF."
        ),
        "steps": [
            "As an Administrator, open Branding & Theme (/settings/branding) from the left sidebar.",
            "Upload your organisation logo (PNG, JPG, or WEBP up to 2 MB). It immediately replaces the generic icon in the sidebar, mobile bar, and every generated Invoice, Quote, Statement, and Financial Report PDF.",
            "Edit your Organisation Display Name and optional Document Header Subtitle (such as Company Registration Number, VAT Number, or Address).",
            "Choose from 6 curated executive presets (Acquiral Classic, Emerald Trust, Royal Indigo, Executive Burgundy, Modern Charcoal, Ocean Corporate) or pick Custom Primary and Accent hex colors with the Live Theme Preview.",
        ],
        "tip": "You can remove a custom logo or reset back to Acquiral Classic Navy & Gold in a single click anytime.",
        "image": "19_branding.png",
        "caption": "Figure 14: Branding & Theme Customization page with Live Theme Preview, Logo Upload, and 6 executive color presets.",
        "narration": (
            "Make Acquiral truly yours under Branding and Theme. Upload your organisation's PNG, JPEG, or WebP logo "
            "and choose from six executive color themes or custom brand colors — applied instantly across the entire workspace "
            "and embedded automatically onto every Invoice, Quote, Statement, and PDF report."
        ),
    },
    {
        "id": "governance-audit-backup",
        "number": "12",
        "eyebrow": "Security & Governance",
        "title": "Immutable Audit Trail, Period Lock & Admin Backups",
        "summary": (
            "Protect your financial integrity with cryptographic SHA-256 audit logging, accounting period locks, role-based access, and full-organisation backups."
        ),
        "steps": [
            "Open Users (/users) to invite team members with tailored roles: Administrator, Director, Finance Manager (with custom PO approval limits), Program Officer, Staff User, or Read-Only Auditor.",
            "Open Audit Trail (/audit-trail) to inspect every login, journal posting, invoice, payment, credit note, branding change, and backup — protected by a verifiable SHA-256 hash chain.",
            "Open Governance & Backup (/settings/governance) to set an Accounting Period Lock (Closing Date) so nobody can backdate or modify closed periods.",
            "Download a password-confirmed Full Organisation Backup (.zip) containing data.json, formatted Excel ledgers, all attachments, and a SHA-256 manifest — and verify any saved backup archive anytime with the built-in Backup Verifier.",
        ],
        "tip": "Assign external accountants or reviewers the 'Auditor (Read-Only)' role so they can inspect reports and the Audit Trail without changing any books.",
        "image": "17_audit_trail.png",
        "caption": "Figure 15: Immutable SHA-256 Audit Trail with live cryptographic chain verification and CSV/PDF/Excel exports.",
        "image_extra": "18_governance.png",
        "caption_extra": "Figure 16: Admin Governance, Accounting Period Lock, Full Organisation Backup (.zip), and Backup Integrity Verifier.",
        "narration": (
            "Finally, stay completely audit-ready with Acquiral's Governance tools. "
            "Every action is recorded in a tamper-evident SHA-256 Audit Trail, Administrators can lock closed accounting periods, "
            "and download password-protected full-organisation backup ZIP archives with cryptographic integrity verification. "
            "Thank you for choosing Acquiral — modern accounting built for clarity, compliance, and growth."
        ),
    },
    {
        "id": "narrative-reports",
        "number": "13",
        "eyebrow": "Organisation Plan · Executive Reporting",
        "title": "Financial & Narrative Report Studio (Editable Word .docx)",
        "summary": (
            "Included on the Organisation plan (and active during your 14-day free trial), the Financial & Narrative Report Studio "
            "combines live, ledger-verified financial statements with structured narrative commentary and exports an editable Microsoft Word (.docx) report."
        ),
        "steps": [
            "Open Reports -> Financial & Narrative (.docx) (/reports/narrative) from the left sidebar and click + New Financial & Narrative Report.",
            "Choose a template tailored to your workspace mode: NGO Donor Grant Report, Quarterly Programme Report, or Annual Trustees' Report — or SME Management Pack, Board & Investor Report, or Bank / Lender Pack.",
            "Select your reporting period, optional Project / Funder (or Job / Cost Centre) scope, and choose which live ledger statements to embed (Income Statement / P&L, Budget vs. Actual, Balance Sheet, and Direct Cash Flow).",
            "Enter optional bullet-point activity notes and click Draft All 6 Sections (or Draft on individual chapters) to generate polished, ledger-grounded prose — then add custom Impact or Operational KPIs and sign-off names.",
            "Click Save & Download Word (.docx) to receive a cover-paged, logo-branded Microsoft Word document that your team can freely edit, comment on, and polish before circulating the final copy.",
        ],
        "tip": "All financial numbers are pulled directly from your General Ledger so they stay 100% accurate, while workflow status (Draft -> In Review -> Finalized) and exports are recorded in your SHA-256 Audit Trail.",
        "image": None,
        "caption": "",
        "narration": (
            "On the Organisation plan, use the Financial and Narrative Report Studio to assemble donor grant reports, "
            "trustees' reports, or SME board and management packs in editable Microsoft Word format, combining verified "
            "ledger tables with AI-assisted narrative commentary and your custom branding."
        ),
    },
]
