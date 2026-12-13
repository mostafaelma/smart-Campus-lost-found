document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('[data-image-input]').forEach(input => {
    input.addEventListener('change', event => {
      const file = event.target.files?.[0];
      const preview = document.querySelector(event.target.dataset.preview);
      if (!file || !preview) return;
      preview.src = URL.createObjectURL(file);
      preview.classList.remove('d-none');
    });
  });
  document.querySelectorAll('[data-confirm]').forEach(button => {
    button.addEventListener('click', event => {
      if (!window.confirm(button.dataset.confirm)) event.preventDefault();
    });
  });
  window.setTimeout(() => {
    document.querySelectorAll('.alert').forEach(alert => {
      if (alert.classList.contains('alert-success')) bootstrap.Alert.getOrCreateInstance(alert).close();
    });
  }, 6000);
});
