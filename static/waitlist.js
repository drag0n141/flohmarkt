'use strict';

const waitlistForm = document.getElementById('waitlist-form');
if (waitlistForm) {
  const grid = document.getElementById('grid');
  const status = document.getElementById('waitlist-status');
  const email = document.getElementById('waitlist-email');
  const submit = document.getElementById('waitlist-submit');

  function updateVisibility() {
    waitlistForm.hidden = Boolean(grid.querySelector('.free')) || !grid.querySelector('.held, .booked');
  }
  new MutationObserver(updateVisibility).observe(grid, {childList: true});
  updateVisibility();

  waitlistForm.addEventListener('submit', async event => {
    event.preventDefault();
    submit.disabled = true;
    status.className = 'hint';
    status.textContent = 'Wird eingetragen …';
    try {
      await apiFetch('/api/waitlist', {email: email.value});
      email.value = '';
      status.textContent = 'Fast geschafft: Bitte bestätige deinen Eintrag über den Link in der E-Mail, die wir dir schicken. Falls du schon bestätigt hast, musst du nichts weiter tun.';
    } catch (error) {
      status.className = 'hint error-text';
      status.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  });
}
