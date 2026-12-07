// Нижний таб-бар: SVG-иконка + подпись, активная вкладка подсвечена.
// Вкладки: Входящие · Сделки · Склад · Ещё. Сделки — клиенты, продажи и
// найденные продажи; Склад — товары, рынок и отчёт за месяц (сегменты —
// screens/hubs.js). В «Ещё» — обзор, аккаунты, настройки.
import { el } from "../utils.js";

// Последний открытый сегмент раздела (его пишет screens/hubs.js в sessionStorage).
// Принимаем только адрес этой же вкладки — чужая строка в хранилище никуда не уведёт.
function lastSegmentHash(t) {
  try {
    const h = sessionStorage.getItem(`ma.hub.${t.hub}`);
    return h && t.match.test(h) ? h : null;
  } catch (e) { return null; }
}

const ICONS = {
  inbox: '<path d="M4 13h4l2 3h4l2-3h4"/><path d="M5.5 5h13l2.5 8v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5z"/>',
  sales: '<path d="M4 19V10"/><path d="M10 19V5"/><path d="M16 19v-6"/><path d="M21 19H3"/>',
  listings: '<path d="M3 7l9-4 9 4-9 4z"/><path d="M3 7v10l9 4 9-4V7"/><path d="M12 11v10"/>',
  more: '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>',
};

const TABS = [
  { icon: "inbox",    label: "Входящие",   hash: "#/pipeline", match: /^#\/(pipeline|thread|review|triage)/ },
  { icon: "sales",    label: "Сделки",     hash: "#/deals",    hub: "deals", match: /^#\/(deals|clients|client|sales|detected)/ },
  { icon: "listings", label: "Склад",      hash: "#/stock",    hub: "stock", match: /^#\/(stock|listings|scout|market)/ },
  { icon: "more",     label: "Ещё",        hash: "#/more",     match: /^#\/(more|settings|accounts|dashboard)/ },
];

export function mountTabbar() {
  if (document.getElementById("tabbar")) return;
  const nav = el(`<nav id="tabbar" aria-label="Разделы"></nav>`);
  TABS.forEach(t => {
    const a = el(`<a class="tab"><svg viewBox="0 0 24 24" aria-hidden="true"></svg><span class="tl"></span></a>`);
    a.href = t.hash;
    a.querySelector("svg").innerHTML = ICONS[t.icon];  // статичная разметка иконок
    a.querySelector(".tl").textContent = t.label;
    a.dataset.tab = t.icon;
    a.setAttribute("aria-label", t.label);  // подпись на узких экранах скрыта
    if (t.hub) {
      // Вход в раздел из другой вкладки — на последний открытый сегмент; повторный тап
      // по активной вкладке — в начало раздела (первый сегмент), как обычно.
      a.addEventListener("click", ev => {
        if (t.match.test(location.hash)) return;
        const last = lastSegmentHash(t);
        if (!last || last === t.hash) return;
        ev.preventDefault();
        location.hash = last;
      });
    }
    nav.appendChild(a);
  });
  (document.getElementById("shell") ?? document.body).appendChild(nav);

  function paint() {
    const h = location.hash || "#/";
    const tabs = nav.querySelectorAll(".tab");
    tabs.forEach((a, i) => {
      const isRoot = TABS[i].hash === "#/pipeline" && (h === "#/" || h === "" || !h.startsWith("#/"));
      a.classList.toggle("active", TABS[i].match.test(h) || isRoot);
    });
  }
  window.addEventListener("hashchange", paint);
  window.addEventListener("ma:hash-reverted", paint);   // роутер отменил переход (несохранённый ввод)
  paint();
}

// Счётчик на вкладке (например «ждут ответа» на Входящих); 0/null — убрать
export function setTabBadge(tab, n) {
  const a = document.querySelector(`#tabbar .tab[data-tab="${tab}"]`);
  if (!a) return;
  let b = a.querySelector(".tb");
  if (!n) { b?.remove(); return; }
  if (!b) { b = document.createElement("span"); b.className = "tb"; a.appendChild(b); }
  b.textContent = n > 99 ? "99+" : String(n);
}
