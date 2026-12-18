/**
 * Acquiral Motion Choreography:
 *  - Refined Hero text entrance (masked editorial line rise + subtle serif settle)
 *  - Calm GPU-accelerated semi-opaque photographic parallax ([data-parallax])
 *  - Scroll-triggered card/section staggers & plate clip-path reveals
 *  - Subtle non-blocking page transition with bfcache reset
 *  - Strictly honors prefers-reduced-motion.
 */
(function () {
  "use strict";

  var reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Always reset leaving state on browser Back/Forward bfcache restore
  window.addEventListener("pageshow", function () {
    document.body.classList.remove("ed-leaving");
  });

  function initReadingProgress() {
    var bar = document.querySelector(".ed-progress-bar");
    if (!bar) return;
    var ticking = false;
    function update() {
      ticking = false;
      var max = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
      var pct = Math.min(1, Math.max(0, window.scrollY / max));
      bar.style.transform = "scaleX(" + pct.toFixed(4) + ")";
    }
    window.addEventListener("scroll", function () {
      if (!ticking) {
        ticking = true;
        window.requestAnimationFrame(update);
      }
    }, { passive: true });
    update();
  }

  function initPageTransitions() {
    if (reducedMotion) return;
    document.addEventListener("click", function (e) {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      var link = e.target.closest("a[href]");
      if (!link) return;
      var href = link.getAttribute("href") || "";
      if (
        !href ||
        href.charAt(0) === "#" ||
        href.indexOf("mailto:") === 0 ||
        href.indexOf("tel:") === 0 ||
        href.indexOf("javascript:") === 0 ||
        link.hasAttribute("download") ||
        link.getAttribute("target") === "_blank" ||
        link.hasAttribute("data-bs-toggle")
      ) {
        return;
      }
      var targetUrl;
      try {
        targetUrl = new URL(link.href, window.location.origin);
      } catch (err) {
        return;
      }
      if (targetUrl.origin !== window.location.origin) return;
      if (targetUrl.pathname === window.location.pathname && targetUrl.search === window.location.search) return;

      e.preventDefault();
      document.body.classList.add("ed-leaving");
      window.setTimeout(function () {
        window.location.href = targetUrl.href;
      }, 150);
    });
  }

  function initMotion() {
    initReadingProgress();
    initPageTransitions();

    if (reducedMotion || typeof window.gsap === "undefined") {
      return;
    }

    var gsap = window.gsap;
    var ScrollTrigger = window.ScrollTrigger;
    if (ScrollTrigger) {
      gsap.registerPlugin(ScrollTrigger);
    }

    // 1. Enhanced Editorial Hero Text Choreography (silky, crisp, non-blocking)
    var lineSans = document.querySelector(".ed-hero-line-sans");
    var lineSerif = document.querySelector(".ed-hero-line-serif");
    var heroReveals = document.querySelectorAll("[data-hero-reveal]");
    var stripCells = document.querySelectorAll(".ed-hero-strip-cell");
    var heroBg = document.querySelector(".ed-parallax-hero .ed-parallax-bg");

    if (lineSans || lineSerif || heroReveals.length) {
      var tl = gsap.timeline({ defaults: { ease: "power3.out" } });

      if (heroBg) {
        tl.from(heroBg, { scale: 1.07, duration: 1.25, ease: "power2.out", clearProps: "scale" }, 0);
      }
      if (lineSans) {
        tl.from(lineSans, {
          yPercent: 108,
          opacity: 0,
          duration: 0.78,
          ease: "power4.out",
          clearProps: "transform,opacity"
        }, 0.08);
      }
      if (lineSerif) {
        tl.from(lineSerif, {
          yPercent: 108,
          opacity: 0,
          letterSpacing: "0.025em",
          duration: 0.88,
          ease: "power4.out",
          clearProps: "transform,opacity,letterSpacing"
        }, 0.20);
      }
      if (heroReveals.length) {
        tl.from(heroReveals, {
          y: 20,
          opacity: 0,
          duration: 0.62,
          stagger: 0.09,
          clearProps: "transform,opacity"
        }, 0.34);
      }
      if (stripCells.length) {
        tl.from(stripCells, {
          y: 14,
          opacity: 0,
          duration: 0.52,
          stagger: 0.06,
          clearProps: "transform,opacity"
        }, 0.46);
      }
    }

    if (!ScrollTrigger) return;

    // 2. Calm Semi-Opaque Photographic Parallax
    gsap.utils.toArray("[data-parallax]").forEach(function (bg) {
      var host = bg.parentElement;
      if (!host) return;
      var speed = parseFloat(bg.getAttribute("data-parallax")) || 14;
      gsap.fromTo(
        bg,
        { yPercent: -speed / 2 },
        {
          yPercent: speed / 2,
          ease: "none",
          scrollTrigger: {
            trigger: host,
            start: "top bottom",
            end: "bottom top",
            scrub: true
          }
        }
      );
    });

    // 3. Smooth Section & Staggered Card / Row Reveals
    gsap.utils.toArray("[data-ed-reveal]").forEach(function (el) {
      gsap.from(el, {
        y: 26,
        opacity: 0,
        duration: 0.72,
        ease: "power3.out",
        clearProps: "transform,opacity",
        scrollTrigger: {
          trigger: el,
          start: "top 86%",
          once: true
        }
      });
    });

    gsap.utils.toArray("[data-ed-stagger]").forEach(function (group) {
      var items = group.querySelectorAll("[data-ed-item]");
      if (!items.length) return;
      gsap.from(items, {
        y: 24,
        opacity: 0,
        duration: 0.65,
        stagger: 0.085,
        ease: "power3.out",
        clearProps: "transform,opacity",
        scrollTrigger: {
          trigger: group,
          start: "top 84%",
          once: true
        }
      });
    });

    // 4. Editorial Plate Curtain Reveal
    gsap.utils.toArray("[data-ed-plate]").forEach(function (el) {
      gsap.fromTo(
        el,
        { clipPath: "inset(7% 0% 0% 0%)", opacity: 0.25, y: 22 },
        {
          clipPath: "inset(0% 0% 0% 0%)",
          opacity: 1,
          y: 0,
          duration: 0.85,
          ease: "power3.out",
          clearProps: "clipPath,transform,opacity",
          scrollTrigger: {
            trigger: el,
            start: "top 85%",
            once: true
          }
        }
      );
    });

    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(function () { ScrollTrigger.refresh(); });
    }
    window.addEventListener("load", function () { ScrollTrigger.refresh(); });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initMotion);
  } else {
    initMotion();
  }
})();
