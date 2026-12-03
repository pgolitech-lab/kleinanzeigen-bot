// Helpers вокруг Telegram WebApp SDK.
// NOTE: telegram-web-app.js должен загружаться SYNC (no async/defer)
// в <head> до этого модуля; иначе window.Telegram.WebApp будет undefined.

export const tg = window.Telegram?.WebApp;

export function ready() {
  if (!tg) return;
  tg.ready();
  tg.expand();
}

export function initData() {
  return tg?.initData ?? "";
}

export function startParam() {
  return tg?.initDataUnsafe?.start_param ?? null;
}

// Диалог подтверждения перед необратимым действием (напр. отправка письма клиенту).
// Возвращает Promise<boolean>. Фоллбэк на window.confirm вне Telegram WebApp.
export function confirm(message) {
  return new Promise((resolve) => {
    if (tg?.showConfirm) {
      tg.showConfirm(message, (ok) => resolve(!!ok));
    } else {
      resolve(window.confirm(message));
    }
  });
}

// Открыть внешнюю ссылку (объявление Kleinanzeigen) в браузере — ЕДИНСТВЕННЫЙ путь.
// Все <a href="https://…"> перехватывает app.js (interceptExternalLinks) и ведёт сюда; экраны
// свои обработчики на ссылки не вешают. Дебаунс общий (не по URL): тап в WebView нередко
// даёт дублирующий click, а каждый вызов запускает внешний intent, и приложение
// Kleinanzeigen открывалось дважды. Окно 2 с > времени холодного старта приложения.
let _lastLinkAt = -Infinity;
export const LINK_DEBOUNCE_MS = 2000;

export function openLink(url, now = (typeof performance !== "undefined" ? performance.now() : Date.now())) {
  if (now - _lastLinkAt < LINK_DEBOUNCE_MS) return false;
  _lastLinkAt = now;
  if (tg?.openLink) tg.openLink(url);
  else window.open(url, "_blank");
  return true;
}

// BackButton API
export function showBack(handler) {
  if (!tg?.BackButton) return;
  tg.BackButton.show();
  tg.BackButton.offClick();
  tg.BackButton.onClick(handler);
}

export function hideBack() {
  if (!tg?.BackButton) return;
  tg.BackButton.offClick();
  tg.BackButton.hide();
}
