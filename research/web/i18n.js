"use strict";

// Bind only messages written by the application. Research records and credentials
// remain ordinary strings, even when their text happens to match a control label.
window.I18n = (() => {
  const storageKey = "ai4sci.ui.language";
  const textMessages = new WeakMap();
  const attributeMessages = new WeakMap();
  const listeners = new Set();
  const supported = value => value === "en" || value === "zh-CN";
  let locale = "zh-CN";
  try {
    const saved = localStorage.getItem(storageKey);
    if (supported(saved)) locale = saved;
  } catch { /* The interface still works when storage is disabled. */ }

  class Message {
    constructor(zh, en, values) {
      this.zh = zh;
      this.en = en;
      this.values = values;
    }
    toString() {
      const template = locale === "en" ? this.en : this.zh;
      if (!this.values.length) return template;
      return template.replace(/\{(\d+)\}/g, (original, index) =>
        Number(index) < this.values.length ? String(this.values[index]) : original);
    }
  }
  const msg = (zh, en, ...values) => new Message(zh, en, values);
  function join(items, zhSeparator = " · ", enSeparator = zhSeparator) {
    if (!items.length) return "";
    const fields = items.map((_, index) => "{" + index + "}");
    return msg(fields.join(zhSeparator), fields.join(enSeparator), ...items);
  }
  function date(seconds, options = {dateStyle: "medium", timeStyle: "short"}) {
    if (!Number.isFinite(seconds)) return "";
    const value = new Date(seconds * 1000);
    if (!Number.isFinite(value.getTime())) return "";
    return msg(value.toLocaleString("zh-CN", options), value.toLocaleString("en", options));
  }
  function error(message) {
    return Object.assign(new Error(String(message)), {localizedMessage: message, uiMessage: message});
  }
  function bindText(target, value) {
    target.data = String(value);
    if (value instanceof Message) textMessages.set(target, value);
  }
  function append(parent, ...items) {
    for (const item of items) {
      if (item instanceof Node) parent.append(item);
      else {
        const part = document.createTextNode("");
        bindText(part, item);
        parent.append(part);
      }
    }
  }
  function text(parent, value) {
    parent.replaceChildren();
    append(parent, value ?? "");
  }
  function attr(element, name, value) {
    element.setAttribute(name, String(value));
    let bindings = attributeMessages.get(element);
    if (value instanceof Message) {
      if (!bindings) attributeMessages.set(element, bindings = new Map());
      bindings.set(name, value);
    } else bindings?.delete(name);
  }
  // Reuse weakly held bindings on a cached subtree when a view reattaches it.
  function refresh(root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    let current = root;
    do {
      const message = textMessages.get(current);
      if (message) current.data = String(message);
      const attributes = attributeMessages.get(current);
      if (attributes) {
        for (const [name, value] of attributes) current.setAttribute(name, String(value));
      }
    } while ((current = walker.nextNode()));
  }
  function switchLanguage(next, persist) {
    if (!supported(next) || next === locale) return;
    locale = next;
    document.documentElement.lang = next;
    if (persist) {
      try { localStorage.setItem(storageKey, next); } catch { /* Keep the tab preference. */ }
    }
    // Keep leases, drafts, focus, and pending requests in the current page.
    refresh(document.documentElement);
    for (const picker of document.querySelectorAll("[data-language-select]")) picker.value = next;
    for (const callback of listeners) callback(next);
  }

  document.documentElement.lang = locale;
  for (const element of document.querySelectorAll("[data-i18n]")) {
    const part = Array.from(element.childNodes).find(n => n.nodeType === Node.TEXT_NODE && n.data.trim());
    if (part) {
      const translation = part.data.replace(/\S[\s\S]*\S|\S/, () => element.dataset.i18n);
      bindText(part, msg(part.data, translation));
    }
  }
  for (const name of ["aria-label", "placeholder", "title"]) {
    for (const element of document.querySelectorAll("[data-i18n-" + name + "]")) {
      attr(element, name, msg(element.getAttribute(name), element.getAttribute("data-i18n-" + name)));
    }
  }
  for (const host of document.querySelectorAll("[data-language-picker]")) {
    const picker = document.createElement("select");
    picker.setAttribute("data-language-select", "");
    picker.setAttribute("aria-label", "Language / 语言");
    for (const [value, label] of [["zh-CN", "简体中文"], ["en", "English"]]) {
      const option = new Option(label, value);
      option.lang = value;
      picker.add(option);
    }
    picker.value = locale;
    picker.addEventListener("change", () => switchLanguage(picker.value, true));
    host.append(picker);
  }
  window.addEventListener("storage", event => {
    if (event.key === storageKey || event.key === null) switchLanguage(event.newValue || "zh-CN", false);
  });
  function onChange(callback) {
    listeners.add(callback);
    return () => listeners.delete(callback);
  }
  return {get locale() { return locale; }, msg, join, date, error, text, attr, append, refresh, onChange};
})();
