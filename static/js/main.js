// BloodConnect – Lightweight Homepage Interactivity (Beginner-Friendly JS)

document.addEventListener('DOMContentLoaded', () => {
  // 1. Add subtle shadow/border to navbar when scrolling down
  const navbar = document.getElementById('mainNavbar');
  if (navbar) {
    const toggleNavbarScroll = () => {
      if (window.scrollY > 20) {
        navbar.classList.add('scrolled');
      } else {
        navbar.classList.remove('scrolled');
      }
    };
    toggleNavbarScroll();
    window.addEventListener('scroll', toggleNavbarScroll);
  }

  // 2. Auto-close mobile navbar menu when a nav link is clicked
  const navCollapse = document.getElementById('navbarNav');
  if (navCollapse && window.bootstrap) {
    navCollapse.querySelectorAll('.nav-link').forEach((link) => {
      link.addEventListener('click', () => {
        const bsCollapse = bootstrap.Collapse.getInstance(navCollapse);
        if (bsCollapse) {
          bsCollapse.hide();
        }
      });
    });
  }

  // 3. Dynamic content for the reusable "Coming Soon" modal
  const comingSoonModal = document.getElementById('comingSoonModal');
  if (comingSoonModal) {
    comingSoonModal.addEventListener('show.bs.modal', (event) => {
      const triggerButton = event.relatedTarget;
      if (!triggerButton) return;

      const moduleName = triggerButton.getAttribute('data-module') || 'Feature';
      const message = triggerButton.getAttribute('data-message') ||
        'This module will be implemented in the next step of BloodConnect.';

      const titleEl = document.getElementById('comingSoonModalLabel');
      const textEl = document.getElementById('comingSoonModalText');

      if (titleEl) titleEl.textContent = `${moduleName} — Coming Soon`;
      if (textEl) textEl.textContent = message;
    });
  }

  // 4. Interactive Blood Group compatibility selector
  const bloodCards = document.querySelectorAll('.bc-blood-card');
  const compatGroupBadge = document.getElementById('compatGroupBadge');
  const compatGroupTag = document.getElementById('compatGroupTag');
  const compatDonateTo = document.getElementById('compatDonateTo');
  const compatReceiveFrom = document.getElementById('compatReceiveFrom');
  const compatSearchLink = document.getElementById('compatSearchLink');

  if (bloodCards.length > 0 && compatGroupBadge) {
    // Highlight O- by default (matches initial panel values)
    bloodCards.forEach((card) => {
      if (card.getAttribute('data-group') === 'O-') {
        card.classList.add('active');
      }

      card.addEventListener('click', () => {
        // Remove active state from all cards
        bloodCards.forEach((c) => {
          c.classList.remove('active');
          c.setAttribute('aria-pressed', 'false');
        });

        // Mark clicked card active
        card.classList.add('active');
        card.setAttribute('aria-pressed', 'true');

        const selectedGroup = card.getAttribute('data-group') || '';

        // Update compatibility summary panel
        compatGroupBadge.textContent = selectedGroup;
        compatGroupTag.textContent = card.getAttribute('data-tag') || '';
        compatDonateTo.textContent = card.getAttribute('data-donate') || '';
        compatReceiveFrom.textContent = card.getAttribute('data-receive') || '';

        if (compatSearchLink) {
          compatSearchLink.href = `/donors/?blood_group=${encodeURIComponent(selectedGroup)}`;
        }
      });
    });
  }

  // 5. Loading state on POST form submission (prevents duplicate double-clicks)
  document.querySelectorAll('form[method="post"]').forEach((form) => {
    form.addEventListener('submit', () => {
      const submitBtn = form.querySelector('button[type="submit"]');
      if (submitBtn && !submitBtn.disabled) {
        submitBtn.disabled = true;
        const originalHtml = submitBtn.innerHTML;
        submitBtn.setAttribute('data-original-html', originalHtml);
        submitBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Processing...';
      }
    });
  });
});
