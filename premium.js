(() => {
  const PAYMENT_NETWORK = ''; // e.g. 'BNB Smart Chain (BEP20)': set the network buyers must pay on
  if (PAYMENT_NETWORK) {
    const note = document.querySelector('#pay-network');
    note.textContent = `Network: ${PAYMENT_NETWORK}`;
    note.hidden = false;
  }
  if (/[?&]from=limit/.test(location.search)) document.querySelector('#limit-note').hidden = false;
  const button = document.querySelector('#copy-address');
  button.addEventListener('click', async () => {
    const target = document.querySelector('#pay-address');
    try {
      await navigator.clipboard.writeText(target.textContent.trim());
      button.textContent = 'Copied ✓';
    } catch (error) {
      const range = document.createRange();
      range.selectNodeContents(target);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      button.textContent = 'Press and hold to copy';
    }
    setTimeout(() => { button.textContent = 'Copy address'; }, 2500);
  });
})();
