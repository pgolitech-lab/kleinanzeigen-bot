// Разделы-хабы таб-бара: «Сделки» (Клиенты · Продажи · Найденные) и
// «Склад» (Товары · Рынок · Отчёт). Сверху — полоса сегментов, под ней —
// прежний экран целиком. У каждого сегмента свой адрес (старые #/clients,
// #/sales, #/detected, #/scout, #/stock/month работают как раньше), поэтому
// ссылки из бота и других экранов ведут сразу в нужный сегмент.
// Переключение — location.replace: «Назад» уводит из раздела, а не листает сегменты.
import { el } from "../utils.js";
import * as clients from "./clients.js";
import { api } from "../api.js";
import { detectedCount, setDetectedCount, onDetectedCount } from "./pipeline.js";

const DEALS = {
  key: "deals",
  label: "Сделки",
  segs: [
    { key: "clients",  hash: "#/clients",  label: "Клиенты",   load: () => clients },
    { key: "sales",    hash: "#/sales",    label: "Продажи",   load: () => import("./sales.js") },
    { key: "detected", hash: "#/detected", label: "Найденные", load: () => import("./detected.js"), badge: detectedCount },
  ],
};
const STOCK = {
  key: "stock",
  label: "Склад",
  segs: [
    { key: "goods",  hash: "#/stock",       label: "Товары", load: () => import("./stock.js") },
    { key: "market", hash: "#/scout",       label: "Рынок",  load: () => import("./market-hub.js") },
    { key: "month",  hash: "#/stock/month", label: "Отчёт",  load: () => import("./stock.js") },
  ],
};

// Последний открытый сегмент раздела (до закрытия Mini App): вкладка таб-бара возвращает
// туда, где оператор был, а не всегда в первый сегмент.
const segKey = hubKey => `ma.hub.${hubKey}`;
function rememberSegment(hub, seg) {
  try { sessionStorage.setItem(segKey(hub.key), seg.hash); } catch (e) { /* без памяти — откроется первый сегмент */ }
}
function segbar(hub, active) {
  const nav = el(`<nav class="segbar" role="tablist"></nav>`);
  nav.setAttribute("aria-label", hub.label);
  hub.segs.forEach(s => {
    const a = el(`<a class="seg" role="tab"><span class="seg-l"></span></a>`);
    a.href = s.hash;
    a.querySelector(".seg-l").textContent = s.label;
    const on = s.key === active;
    a.classList.toggle("active", on);
    a.setAttribute("aria-selected", on ? "true" : "false");
    if (s.badge) {
      const b = el(`<span class="seg-n"></span>`);
      const paint = n => {
        b.hidden = !n;
        b.textContent = n > 99 ? "99+" : String(n || "");
      };
      paint(s.badge());
      a.appendChild(b);
      // число меняется (приняли/отклонили находку, пришёл опрос входящих) — бейдж следом
      const off = onDetectedCount(n => { if (nav.isConnected) paint(n); else off(); });
    }
    a.addEventListener("click", ev => {
      ev.preventDefault();
      if (on) return;
      // replace, а не новая запись истории: «Назад» не должен листать сегменты
      try { location.replace(s.hash); } catch (e) { location.hash = s.hash; }
    });
    nav.appendChild(a);
  });
  return nav;
}

// Прямой заход в «Сделки» (ссылка, перезагрузка) минуя «Входящие»: число находок
// ещё неизвестно — берём из сводки входящих (дешёвый счётчик, без LLM).
let _warming = false;
async function warmDetected() {
  if (detectedCount() != null || _warming) return;
  _warming = true;
  try {
    const r = await api("/api/ma/pipeline");
    const n = r?.summary?.detected_pending;
    if (n != null && detectedCount() == null) setDetectedCount(n);
  } catch (e) {
    console.warn("[hub] detected count failed:", e);  // бейдж просто не покажется
  } finally {
    _warming = false;
  }
}

// Экран сегмента: { render(mount, params) } — params уходят вложенному экрану как есть.
function segment(hub, key) {
  const seg = hub.segs.find(s => s.key === key);
  return {
    async render(mount, params = {}) {
      const body = el(`<div class="hub-body"></div>`);
      const root = el(`<div class="hub"></div>`);
      root.append(segbar(hub, key), body);
      mount.replaceChildren(root);
      rememberSegment(hub, seg);
      if (hub === DEALS && key !== "detected") warmDetected();
      let mod;
      try {
        mod = await seg.load();
      } catch (e) {
        console.error("[hub] segment load failed:", e);
        if (body.isConnected) body.replaceChildren(el(`<div class="empty"><p>Не удалось загрузить раздел. Проверьте интернет и откройте его ещё раз.</p></div>`));
        return;
      }
      if (!body.isConnected) return;
      await mod.render(body, params);
    },
  };
}

export const dealsClients  = segment(DEALS, "clients");
export const dealsSales    = segment(DEALS, "sales");
export const dealsDetected = segment(DEALS, "detected");
export const stockGoods    = segment(STOCK, "goods");
export const stockMarket   = segment(STOCK, "market");
export const stockMonth    = segment(STOCK, "month");
