const refresh = document.querySelector('#refresh');
const label = refresh.querySelector('span');
const total = document.querySelector('#total');
const latest = document.querySelector('#latest');
const zone = document.querySelector('#zone');
const comparison = document.querySelector('#comparison');
const error = document.querySelector('#error');
let messageTimer;

async function updateSummary(manual = false) {
  if (document.hidden || refresh.hasAttribute('aria-busy')) return;
  refresh.setAttribute('aria-busy', 'true');
  try {
    const response = await fetch('/excel?summary=1', {
      cache: 'no-store', signal: AbortSignal.timeout(10000)
    });
    if (response.status === 403) {
      location.replace('/excel');
      return;
    }
    if (!response.ok) throw new Error();
    const data = await response.json();
    const date = data.latest || 'Заявок пока нет';
    const changed = total.textContent !== String(data.count) || latest.textContent !== date;
    if (changed) {
      total.textContent = data.count;
      latest.textContent = date;
      zone.hidden = !data.latest;
    }
    if (comparison.textContent !== (data.comparison || '')) {
      comparison.textContent = data.comparison || '';
      comparison.hidden = !data.comparison;
    }
    error.hidden = true;
    if (manual) {
      clearTimeout(messageTimer);
      label.textContent = changed ? 'Обновлено' : 'Проверено';
      messageTimer = setTimeout(() => { label.textContent = 'Обновить'; }, 2500);
    }
  } catch {
    error.textContent = 'Не удалось обновить сводку. Показаны предыдущие данные.';
    error.hidden = false;
  } finally {
    refresh.removeAttribute('aria-busy');
  }
}

refresh.addEventListener('click', event => {
  event.preventDefault();
  updateSummary(true);
});
document.addEventListener('visibilitychange', () => updateSummary());
document.querySelector('.actions').addEventListener('submit', event => {
  if (event.submitter?.value === 'download') setTimeout(updateSummary, 1500);
});
window.addEventListener('pageshow', event => {
  if (event.persisted) updateSummary();
});
setInterval(updateSummary, 60000);
