window.UI = (() => {
  // Top Progress Bar
  let bar;
  function progress(pct) {
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'top-progress';
      document.body.appendChild(bar);
    }
    bar.style.opacity = '1';
    bar.style.width = `${pct}%`;
    if (pct >= 100) setTimeout(() => { bar.style.opacity = '0'; bar.style.width = '0'; }, 280);
  }

  // Toast
  let toastBox;
  function toast(msg, type = 'info', ms = 3200) {
    if (!toastBox) {
      toastBox = document.createElement('div');
      toastBox.className = 'toast-stack';
      document.body.appendChild(toastBox);
    }
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.innerHTML = `<span>${msg}</span><button type="button" style="background:none;border:none;color:#fff;cursor:pointer;font-weight:700;">×</button>`;
    el.querySelector('button').onclick = () => el.remove();
    toastBox.appendChild(el);
    setTimeout(() => el.remove(), ms);
  }

  // Snackbar with optional action button
  let snack;
  function snackbar(msg, actionLabel, onAction) {
    if (!snack) {
      snack = document.createElement('div');
      snack.className = 'snackbar';
      document.body.appendChild(snack);
    }
    snack.innerHTML = `<span>${msg}</span>` + (actionLabel ? `<button type="button" class="btn btn-text" style="color:#4ade80;padding:0;">${actionLabel}</button>` : '');
    if (actionLabel && onAction) snack.querySelector('button').onclick = () => { onAction(); snack.classList.remove('show'); };
    snack.classList.add('show');
    clearTimeout(snack._t);
    snack._t = setTimeout(() => snack.classList.remove('show'), 4000);
  }

  // Fullscreen Loader
  function fullscreen(show, text = 'Loading...') {
    let ov = document.getElementById('uiFsLoader');
    if (!ov) {
      ov = document.createElement('div');
      ov.id = 'uiFsLoader';
      ov.className = 'fs-loader';
      ov.innerHTML = `<span class="spinner dark" style="width:32px;height:32px;border-width:3px;"></span><strong id="uiFsText"></strong>`;
      document.body.appendChild(ov);
    }
    ov.querySelector('#uiFsText').textContent = text;
    ov.classList.toggle('show', !!show);
  }

  // Button Loading State
  function btnLoad(btn, label = 'Please wait...') {
    if (!btn || btn.dataset.orig) return;
    btn.dataset.orig = btn.innerHTML;
    btn.classList.add('is-loading');
    btn.innerHTML = `<span class="spinner"></span><span>${label}</span>`;
  }

  // Hamburger Drawer
  function toggleDrawer(open) {
    document.getElementById('navDrawer')?.classList.toggle('open', open);
    document.getElementById('navDrawerBg')?.classList.toggle('open', open);
  }

  // Bottom Sheet
  function toggleSheet(id, open) {
    document.getElementById(id)?.classList.toggle('open', open);
  }

  // Tabs (with optional swipe gesture support)
  function switchTab(group, targetId) {
    document.querySelectorAll(`[data-tab-group="${group}"]`).forEach(b => {
      b.classList.toggle('active', b.dataset.target === targetId);
    });
    document.querySelectorAll(`[data-panel-group="${group}"]`).forEach(p => {
      p.classList.toggle('active', p.id === targetId);
    });
  }

  // Auto-wire all forms to show button spinner + top progress bar
  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (form.dataset.noLoader) return;
    const btn = form.querySelector('button[type="submit"]');
    if (btn) btnLoad(btn, btn.dataset.loadingText || 'Processing...');
    progress(65);
  });

  // Pull-to-refresh on mobile touch devices
  let touchStartY = 0;
  window.addEventListener('touchstart', (e) => {
    if (window.scrollY === 0) touchStartY = e.touches[0].clientY;
  }, { passive: true });
  window.addEventListener('touchmove', (e) => {
    const bar = document.getElementById('ptrBar');
    if (bar && window.scrollY === 0 && e.touches[0].clientY - touchStartY > 70) {
      bar.classList.add('active');
    }
  }, { passive: true });
  window.addEventListener('touchend', () => {
    const bar = document.getElementById('ptrBar');
    if (bar && bar.classList.contains('active')) {
      progress(80);
      location.reload();
    }
  });

  // Gesture Swipe Left/Right on Banner Carousel
  document.addEventListener('DOMContentLoaded', () => {
    progress(100);
    const track = document.getElementById('wishBannerTrack');
    if (track && typeof window.goToBanner === 'function') {
      let sx = 0;
      track.addEventListener('touchstart', (e) => { sx = e.touches[0].clientX; }, { passive: true });
      track.addEventListener('touchend', (e) => {
        const dx = e.changedTouches[0].clientX - sx;
        const slides = track.querySelectorAll('.banner-slide');
        if (Math.abs(dx) > 45 && slides.length > 1) {
          const cur = [...slides].findIndex(s => s.classList.contains('active'));
          const next = dx < 0 ? (cur + 1) % slides.length : (cur - 1 + slides.length) % slides.length;
          window.goToBanner(next);
        }
      });
    }
  });

  return { progress, toast, snackbar, fullscreen, btnLoad, toggleDrawer, toggleSheet, switchTab };
})();