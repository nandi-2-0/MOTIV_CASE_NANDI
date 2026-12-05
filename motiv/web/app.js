"use strict";

const byId = id => document.getElementById(id);
const messages = byId("messages");
const statusLine = byId("status");
const input = byId("question");
const send = byId("send");
const profile = byId("profile");
let session = null;
let working = false;
let demo = false;
let generation = 0;
let stream = null;

function add(parent, tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}

function bottom() {
  const area = byId("conversation");
  area.scrollTop = area.scrollHeight;
}

function showStatus(text) {
  statusLine.textContent = text;
  bottom();
}

function enabled() {
  send.disabled = !session || working || !input.value.trim();
  document.querySelectorAll("[data-topic]").forEach(button => { button.disabled = !session || working; });
}

async function post(path, body, token, signal) {
  const headers = {"Content-Type": "application/json"};
  if (token) headers.Authorization = "Bearer " + token;
  const response = await fetch(path, {method: "POST", headers, body: JSON.stringify(body), signal});
  if (!response.ok) throw new Error("request rejected");
  return response;
}

function beginSession() {
  stream?.abort();
  session = null;
  working = false;
  messages.replaceChildren();
  byId("intro").hidden = false;
  input.value = "";
  enabled();
  return ++generation;
}

async function selectProfile() {
  const current = beginSession();
  const number = Number(profile.value);
  showStatus("Открываю тестовую сессию…");
  try {
    const reply = await post("/v2/demo/login", {profile: number, password: "motiv-demo-" + number});
    const credentials = await reply.json();
    if (current !== generation) return;
    session = credentials;
    showStatus("");
  } catch {
    if (current === generation) showStatus("Не удалось открыть тестовую сессию. Выберите профиль ещё раз.");
  } finally { enabled(); }
}

async function sendMessage(text) {
  if (!session || working || !text.trim()) return;
  const current = generation;
  const credentials = session;
  const controller = new AbortController();
  stream = controller;
  working = true;
  byId("intro").hidden = true;
  add(messages, "p", text, "user");
  input.value = "";
  enabled();
  showStatus("Начинаю проверку обращения…");
  try {
    const response = await post("/v2/sessions/" + credentials.session_id + "/messages", {text},
                                credentials.token, controller.signal);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    let receivedResult = false;
    while (true) {
      const {value, done} = await reader.read();
      if (done || current !== generation) break;
      pending += decoder.decode(value, {stream: true});
      const lines = pending.split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.type === "status") showStatus(event.text);
        if (event.type === "result") {
          receivedResult = true;
          showStatus("");
          showResult(event);
        }
      }
    }
    if (!receivedResult && current === generation) throw new Error("response incomplete");
  } catch {
    if (current === generation) showStatus("Ответ не получен. Проверьте соединение и повторите запрос.");
  } finally {
    if (current === generation) {
      working = false;
      enabled();
      bottom();
    }
  }
}

function showResult(event) {
  const card = add(messages, "article", "", "answer");
  add(card, "p", event.text);
  if (event.facts.length) {
    const list = add(card, "dl");
    for (const fact of event.facts) {
      const row = add(list, "div");
      add(row, "dt", fact.label);
      const value = add(row, "dd", fact.value);
      value.title = fact.source;
    }
  }
  if (event.link) showLink(card, event.link.href, event.link.label);
  if (event.action) showAction(card, event.action);
  if (event.route === "clarify") {
    const buttons = add(card, "div", "", "action quick");
    for (const [label, text] of [["Интернет", "Не работает интернет"], ["Списания", "За что списали деньги?"], ["Тариф", "Какой у меня тариф?"]]) {
      const button = add(buttons, "button", label);
      button.addEventListener("click", () => sendMessage(text));
    }
  }
}

function showLink(parent, href, label) {
  const url = new URL(href, location.origin);
  const localDemo = demo && url.origin === location.origin && url.pathname === "/demo-info";
  if (localDemo || url.protocol === "https:") {
    const link = add(parent, "a", label, "link");
    link.href = url.href;
    link.rel = "noreferrer";
  }
}

function showAction(card, action) {
  const box = add(card, "section", "", "action");
  const kind = action.kind;
  let title = "Передать оператору";
  if (kind === "service") {
    title = action.direction === "activate" ? "Подключить" : "Отключить";
    add(box, "strong", action.service.name + " · " + action.price_text);
    add(box, "p", action.service.conditions);
  }
  if (kind === "handoff") add(box, "p", action.summary);
  if (kind === "payment") title = "Пополнить на " + action.amount_text;
  const region = add(box, "div", "", "controls");
  const launch = add(region, "button", title, "primary");
  const cancel = kind === "service" ? add(region, "button", "Отмена") : null;
  const feedback = add(box, "p");
  feedback.setAttribute("role", "status");
  const credentials = session;
  const current = generation;
  let busy = false;

  async function step(name, sms) {
    if (busy || generation !== current) return;
    busy = true;
    region.querySelectorAll("button").forEach(button => { button.disabled = true; });
    feedback.textContent = name === "code" ? "Проверяю код и ответ биллинга…" :
      kind === "service" && name === "start" ? "Проверяю доступность и отправляю SMS…" : "Жду подтверждение стенда…";
    try {
      const reply = await post("/v2/sessions/" + credentials.session_id + "/actions/" + action.id,
                               {step: name, ...(sms ? {sms} : {})}, credentials.token);
      const event = await reply.json();
      if (generation !== current) return;
      if (event.state === "sms_sent") {
        feedback.textContent = event.invalid_code ? "Неверный код. Попробуйте ещё раз." :
          demo ? "Демо SMS: 431927" : "Введите код из SMS.";
        region.replaceChildren();
        const form = add(region, "form", "", "controls");
        const label = add(form, "label", "Код из SMS");
        const code = add(label, "input");
        code.type = "password";
        code.inputMode = "numeric";
        code.autocomplete = "one-time-code";
        code.pattern = "[0-9]{4,8}";
        code.required = true;
        const confirm = add(form, "button", "Подтвердить", "primary");
        confirm.type = "submit";
        form.addEventListener("submit", e => {
          e.preventDefault();
          const value = code.value;
          code.value = "";
          step("code", value);
        });
        const stop = add(region, "button", "Отмена");
        stop.addEventListener("click", () => step("cancel"));
        code.focus({preventScroll: true});
      } else {
        region.replaceChildren();
        if (event.state === "completed") {
          if (kind === "payment") {
            feedback.textContent = "Ссылка на пополнение готова.";
            showLink(region, event.reference, "Открыть пополнение");
          } else {
            feedback.textContent = kind === "handoff" ? "Передано оператору." : "Биллинг подтвердил изменение услуги.";
          }
        } else {
          feedback.textContent = ({
            cancelled: "Отменено.", expired: "Срок подтверждения истёк. Запросите услугу снова.",
            rejected: "Изменение не выполнено. Проверьте условия и код.",
            proposed: "Сначала запросите код.",
          })[event.state] || "Результат не подтверждён. Проверьте состояние услуги или обратитесь в поддержку.";
        }
      }
    } catch { feedback.textContent = "Ответ не получен. Результат операции пока неизвестен."; }
    finally {
      busy = false;
      region.querySelectorAll("button").forEach(button => { button.disabled = false; });
      bottom();
    }
  }
  launch.addEventListener("click", () => step("start"));
  cancel?.addEventListener("click", () => step("cancel"));
}

byId("composer").addEventListener("submit", event => { event.preventDefault(); sendMessage(input.value.trim()); });
input.addEventListener("input", enabled);
profile.addEventListener("change", selectProfile);
document.querySelectorAll("[data-topic]").forEach(button => button.addEventListener("click", () => sendMessage(button.dataset.topic)));
window.visualViewport?.addEventListener("resize", () => {
  document.documentElement.style.setProperty("--viewport", window.visualViewport.height + "px");
  bottom();
});

async function initialize() {
  try {
    const config = await (await fetch("/v2/config")).json();
    demo = config.mode === "demo";
    if (demo) {
      config.profiles.forEach((name, index) => {
        const option = add(profile, "option", (index + 1) + " · " + name);
        option.value = index + 1;
      });
      profile.value = "3";
      byId("demo").hidden = false;
      await selectProfile();
    } else {
      showStatus("Ожидаю вход из приложения МОТИВ…");
      // Хост вызывает этот метод после загрузки WebView. Контракт хоста согласуется со стендом.
      window.motivBind = async token => {
        const current = beginSession();
        try {
          const reply = await post("/v2/sessions", {}, token);
          const data = await reply.json();
          if (current !== generation) return;
          session = {token, session_id: data.session_id};
          showStatus("");
        } catch { if (current === generation) showStatus("Не удалось подтвердить номер."); }
        finally { enabled(); }
      };
    }
  } catch { showStatus("Поддержка временно недоступна."); }
}
enabled();
initialize();
