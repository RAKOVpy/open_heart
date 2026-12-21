const header = document.querySelector('.header');
const menuButton = header.querySelector('.menu-toggle');
const navigation = document.querySelector('#navigation');
const mobile = window.matchMedia('(max-width: 960px)');

function setMenu(open) {
  if (header.classList.contains('menu-open') === open) return;
  header.classList.toggle('menu-open', open);
  menuButton.setAttribute('aria-expanded', String(open));
  menuButton.setAttribute('aria-label', open ? 'Закрыть меню' : 'Открыть меню');
}

menuButton.addEventListener('click', () => {
  const open = !header.classList.contains('menu-open');
  setMenu(open);
  if (open) navigation.querySelector('a').focus({ preventScroll: true });
});
mobile.addEventListener('change', () => setMenu(false));
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && header.classList.contains('menu-open')) {
    setMenu(false);
    menuButton.focus();
  }
});
document.addEventListener('click', (event) => {
  if (!menuButton.contains(event.target)) setMenu(false);
});
document.addEventListener('focusin', (event) => {
  if (!header.contains(event.target)) setMenu(false);
});
header.classList.add('menu-ready');

const tabList = document.querySelector('.day-tabs');
const tabs = Array.from(tabList.querySelectorAll('button'));
const nextDay = document.querySelector('.next-day');
const panels = tabs.map((tab) => document.getElementById(tab.getAttribute('aria-controls')));

function selectDay(index) {
  tabs.forEach((tab, i) => {
    const active = i === index;
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    panels[i].hidden = !active;
  });
}

tabList.setAttribute('role', 'tablist');
tabs.forEach((tab, index) => {
  tab.setAttribute('role', 'tab');
  panels[index].setAttribute('role', 'tabpanel');
  panels[index].setAttribute('aria-labelledby', tab.id);
  panels[index].tabIndex = 0;
  tab.addEventListener('click', () => selectDay(index));
  tab.addEventListener('keydown', (event) => {
    const directions = {
      ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length,
      Home: 0,
      End: tabs.length - 1
    };
    const target = directions[event.key];
    if (typeof target !== 'number') return;
    event.preventDefault();
    selectDay(target);
    tabs[target].focus();
  });
});
nextDay.addEventListener('click', () => {
  selectDay(1);
  tabs[1].focus({ preventScroll: true });
  document.querySelector('#program').scrollIntoView();
});
selectDay(0);
tabList.hidden = false;
nextDay.hidden = false;

const dialog = document.querySelector('#registration-dialog');
const form = document.querySelector('#signup');
const fields = form.elements;
const nameFields = [fields.familyName, fields.givenName, fields.middleName];
const submit = form.querySelector('[type="submit"]');
const feedback = document.querySelector('#feedback');
const confirmation = document.querySelector('#confirmation');
const preview = document.querySelector('#preview');
const ages = document.querySelector('#ages');
const food = document.querySelector('#child-food');
const children = document.querySelector('#child-details');
let mode = 'loading';
let pending = false;
let attempt;

function showFeedback(text = '', error = false) {
  feedback.hidden = !text;
  feedback.textContent = text;
  feedback.classList.toggle('error', error);
}

function updateChildren() {
  const withChildren = fields.children.value === 'yes';
  const meals = fields.plan.value !== 'basic';
  children.disabled = children.hidden = !withChildren;
  food.disabled = food.hidden = !withChildren || !meals;
  document.querySelector('#meal-note').hidden = !(meals && fields.days.value === 'friday');
  if (food.hidden) food.querySelectorAll('input').forEach(input => input.checked = false);
  if (!withChildren) {
    ages.replaceChildren();
    fields.count.value = 1;
    return;
  }
  if (!fields.count.validity.valid) return;
  const count = fields.count.valueAsNumber;
  while (ages.childElementCount > count) ages.lastElementChild.remove();
  while (ages.childElementCount < count) {
    const label = document.createElement('label');
    label.textContent = 'Ребёнок ' + (ages.childElementCount + 1);
    const input = document.createElement('input');
    Object.assign(input, { name: 'age', type: 'number', min: '0', max: '17', step: '1',
      inputMode: 'numeric', required: true, placeholder: 'Лет' });
    label.append(input);
    ages.append(label);
  }
}

function updateButton() {
  submit.disabled = pending || mode === 'loading' || mode === 'offline';
  submit.textContent = pending ? 'Отправляем…' : mode === 'preview' ? 'Проверить анкету' : 'Отправить заявку';
  preview.hidden = mode !== 'preview';
}

async function checkAvailability() {
  if (location.protocol === 'file:') {
    mode = 'preview';
  } else {
    try {
      const result = await fetch('./api/status', {cache: 'no-store', signal: AbortSignal.timeout(8000)});
      if (!result.ok) throw new Error();
      const status = await result.json();
      mode = status.open === true ? 'live' : 'preview';
    } catch {
      mode = 'offline';
      showFeedback('Регистрация сейчас недоступна. Закройте анкету и откройте её позже.', true);
    }
  }
  updateButton();
}

function resetForm() {
  form.reset();
  updateChildren();
  showFeedback();
  attempt = undefined;
  form.hidden = false;
  confirmation.hidden = true;
}

document.querySelectorAll('[data-registration]').forEach(link => {
  link.setAttribute('aria-haspopup', 'dialog');
  link.addEventListener('click', event => {
    event.preventDefault();
    if (!pending) {
      if (!confirmation.hidden) resetForm();
      if (link.dataset.registration) fields.plan.value = link.dataset.registration;
      updateChildren();
      if (mode === 'offline') {
        mode = 'loading';
        showFeedback();
        updateButton();
        checkAvailability();
      }
    }
    dialog.showModal();
    dialog.scrollTop = 0;
  });
});
dialog.querySelector('.close').addEventListener('click', () => dialog.close());
confirmation.querySelector('button').addEventListener('click', () => dialog.close());
dialog.addEventListener('click', event => {
  if (event.target === dialog) dialog.close();
});
form.addEventListener('input', event => {
  event.target.setCustomValidity('');
  if (nameFields.includes(event.target)) fields.familyName.setCustomValidity('');
  if (['plan', 'days', 'children', 'count'].includes(event.target.name)) updateChildren();
  if (mode !== 'offline') showFeedback();
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (submit.disabled) return;
  for (const input of [fields.familyName, fields.givenName, fields.city]) {
    if (!input.value.trim()) {
      input.setCustomValidity('Заполните это поле.');
      input.reportValidity();
      return;
    }
  }
  const fullName = nameFields.map(input => input.value.trim()).filter(Boolean).join(' ');
  if (fullName.length > 160) {
    fields.familyName.setCustomValidity('Фамилия, имя и отчество вместе должны занимать не больше 160 символов.');
    fields.familyName.reportValidity();
    return;
  }
  if (mode === 'preview') {
    showFeedback('Анкета заполнена. В режиме просмотра заявка не отправляется.');
    return;
  }
  const data = new FormData(form);
  const payload = JSON.stringify({
    plan: fields.plan.value, fullName,
    city: fields.city.value.trim(), church: fields.church.value.trim(),
    days: fields.days.value, stay: fields.stay.value, children: fields.children.value,
    ages: data.getAll('age').map(Number), childMeals: data.get('childMeals'),
    consent: fields.consent.checked
  });
  // Сохранить идентификатор при повторной отправке после обрыва связи.
  if (attempt?.payload !== payload) {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
    attempt = {id, payload};
  }
  pending = true;
  form.inert = true;
  showFeedback();
  updateButton();
  try {
    const res = await fetch(form.action, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: attempt.id, ...JSON.parse(payload)}),
      signal: AbortSignal.timeout(15000)
    });
    if (!res.ok || (await res.json()).accepted !== true) {
      showFeedback(res.status === 400 ? 'Проверьте заполненные поля.' :
        'Не удалось отправить заявку. Попробуйте ещё раз позже.', true);
      return;
    }
    resetForm();
    form.hidden = true;
    confirmation.hidden = false;
    dialog.scrollTop = 0;
    confirmation.querySelector('h3').focus();
  } catch {
    showFeedback('Не удалось подтвердить отправку. Проверьте соединение и повторите попытку.', true);
  } finally {
    pending = false;
    form.inert = false;
    updateButton();
  }
});
checkAvailability();
