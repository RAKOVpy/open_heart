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
if (typeof dialog.showModal === 'function') {
  document.querySelectorAll('[data-registration]').forEach((link) => {
    link.setAttribute('aria-haspopup', 'dialog');
    link.addEventListener('click', (event) => {
      event.preventDefault();
      dialog.showModal();
    });
  });
  dialog.querySelector('.close').addEventListener('click', () => dialog.close());
  dialog.querySelector('a[href="#participation"]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) dialog.close();
  });
}
