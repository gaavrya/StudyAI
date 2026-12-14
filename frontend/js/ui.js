export const $ = (id) => document.getElementById(id);
const paths = {
  book: "M3 4q5-1 9 3 4-4 9-3v14q-5-1-9 3-4-4-9-3z M12 7v14",
  plus: "M12 5v14 M5 12h14",
  search: "M20 20l-5-5 M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0",
  settings: "M4 7h7m4 0h5M4 17h3m4 0h9 M11 4v6m-4 4v6",
  sun: "M12 2v2m0 16v2M2 12h2m16 0h2M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2 M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  panel: "M3 4h18v16H3z M9 4v16",
  files: "M8 3h9l4 4v12H8z M4 7v15h12 M16 3v5h5",
  list: "M8 6h13M8 12h13M8 18h9 M3 6h1M3 12h1M3 18h1",
  compare: "M4 4h6v16H4z M14 4h6v16h-6z",
  clip: "M8 13l7-7a3 3 0 0 1 4 4L9 20a5 5 0 0 1-7-7L13 2 M5 15l9-9",
  send: "M4 11l16-7-6 16-3-7-7-2z M11 13l9-9",
  x: "M6 6l12 12M18 6L6 18",
  stop: "M6 6h12v12H6z",
};
export function icon(node, name) {
  node.innerHTML =
    '<svg class="ico" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="' +
    paths[name] +
    '"/></svg>';
}
export function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
let timer;
export function toast(message) {
  const box = $("toast");
  (document.querySelector("dialog[open]") || document.body).append(box);
  box.textContent = message;
  box.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (box.hidden = true), 5500);
}
export function action(text, handler) {
  const n = el("button", text);
  n.type = "button";
  n.onclick = () =>
    Promise.resolve()
      .then(handler)
      .catch((e) => toast(e.message));
  return n;
}
export async function api(path, method = "GET", body) {
  const opt = { method };
  if (body instanceof FormData) opt.body = body;
  else if (body) {
    opt.headers = { "Content-Type": "application/json" };
    opt.body = JSON.stringify(body);
  }
  const res = await fetch("/api" + path, opt);
  if (!res.ok) {
    const obj = await res.json().catch(() => ({}));
    throw Error(
      typeof obj.detail === "string"
        ? obj.detail
        : "Ошибка запроса (" + res.status + ")",
    );
  }
  return res.status === 204 ? null : res.json();
}
export function clock(iso) {
  return new Date(iso).toLocaleTimeString("ru", {
    hour: "2-digit",
    minute: "2-digit",
  });
}
export function pdfLink(id, page = 1) {
  const a = el("a", "Открыть PDF");
  a.href =
    "/api/documents/" + encodeURIComponent(id) + "/file#page=" + Number(page);
  a.target = "_blank";
  a.rel = "noopener";
  return a;
}
export function message(msg, regen) {
  const node = el("article", undefined, msg.role);
  node.append(
    el(
      "small",
      (msg.role === "assistant" ? "StudyAI" : "Вы") +
        " · " +
        clock(msg.created_at),
    ),
  );
  if (msg.role === "user") {
    node.append(el("p", msg.content));
    return node;
  }
  const body = el("div", undefined, "answer");
  body.innerHTML = msg.html;
  node.append(body);
  body.querySelectorAll("pre").forEach((pre) => {
    const code = pre.textContent;
    pre.prepend(action("Копировать код", () => copy(code)));
  });
  for (const s of msg.sources) {
    const d = el("details");
    d.append(
      el(
        "summary",
        "[" + s.number + "] " + s.document_name + " · стр. " + s.page_number,
      ),
      el("p", s.excerpt),
      s.document_id
        ? pdfLink(s.document_id, s.page_number)
        : el("small", "Исходный файл удалён"),
    );
    node.append(d);
  }
  if (msg.status !== "complete")
    node.append(
      el(
        "small",
        {
          error: "Ошибка генерации",
          stopped: "Генерация остановлена",
          generating: "Идёт генерация…",
        }[msg.status],
      ),
    );
  node.append(action("Копировать", () => copy(msg.content)));
  if (regen) node.append(action("Повторить ответ", regen));
  return node;
}
async function copy(text) {
  await navigator.clipboard.writeText(text);
  toast("Скопировано");
}
