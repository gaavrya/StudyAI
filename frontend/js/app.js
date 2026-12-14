import { $, el, icon, api, action, toast, message, pdfLink } from "./ui.js";
let chats = [],
  active = null,
  config,
  busy = false,
  controller = null,
  selection = 0;
const chatPath = () => "/chats/" + active;
const mobile = () => matchMedia("(max-width:650px)").matches;
function theme(value) {
  document.documentElement.dataset.theme = value;
  localStorage.setItem("study-theme", value);
}
theme(localStorage.getItem("study-theme") || "dark");
document.body.classList.toggle("fold", mobile());
document
  .querySelectorAll("[data-icon]")
  .forEach((n) => icon(n, n.dataset.icon));
document
  .querySelectorAll(".close")
  .forEach((n) => (n.onclick = () => n.closest("dialog").close()));
$("toggle").onclick = () => document.body.classList.toggle("fold");
document.querySelector("main").addEventListener(
  "click",
  (e) => {
    if (
      mobile() &&
      !document.body.classList.contains("fold") &&
      !e.target.closest("#toggle")
    ) {
      e.stopPropagation();
      document.body.classList.add("fold");
    }
  },
  true,
);
$("theme").onclick = () =>
  theme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
function setBusy(value) {
  busy = value;
  for (const id of ["newChat", "attach", "drop", "prefs"])
    $(id).disabled = value;
  $("chats").inert = value;
  $("messages").inert = value;
  $("send").disabled = value && !controller;
  $("send").ariaLabel = $("send").title = controller
    ? "Остановить"
    : "Отправить";
  icon($("send"), controller ? "stop" : "send");
}
async function listChats() {
  chats = await api("/chats");
  drawChats();
}
function drawChats() {
  const nav = $("chats");
  nav.replaceChildren();
  for (const c of chats.filter((x) =>
    x.title.toLowerCase().includes($("search").value.toLowerCase()),
  )) {
    const row = el(
      "div",
      undefined,
      "chatrow" + (c.id === active ? " active" : ""),
    );
    const open = action(c.title, () => select(c.id));
    open.title = c.title;
    const menu = el("details"),
      summary = el("summary", "⋯");
    summary.ariaLabel = "Действия с чатом " + c.title;
    const items = el("div", undefined, "menu");
    items.append(
      action("Переименовать", async () => {
        const title = prompt("Название чата", c.title)?.trim();
        if (!title) return;
        await api("/chats/" + c.id, "PATCH", { title });
        await listChats();
        updateTitle();
      }),
      action("Удалить", async () => {
        if (!confirm("Удалить чат «" + c.title + "» и все его документы?"))
          return;
        await api("/chats/" + c.id, "DELETE");
        await listChats();
        if (active === c.id) await select(chats[0]?.id);
      }),
    );
    menu.append(summary, items);
    row.append(open, menu);
    nav.append(row);
  }
  if (!nav.children.length) nav.append(el("small", "Чаты не найдены"));
  nav.inert = busy;
}
function updateTitle() {
  $("title").textContent =
    chats.find((c) => c.id === active)?.title || "Новый чат";
}
async function select(id, force = false) {
  if (busy && !force) return;
  const wasBusy = busy;
  setBusy(true);
  try {
    if (!id) {
      const c = await api("/chats", "POST");
      id = c.id;
      await listChats();
    }
    active = id;
    localStorage.setItem("study-chat", id);
    updateTitle();
    drawChats();
    if (mobile()) document.body.classList.add("fold");
    const token = ++selection;
    const [msgs, docs] = await Promise.all([
      api(chatPath() + "/messages"),
      api(chatPath() + "/documents"),
    ]);
    if (token !== selection) return;
    $("messages").replaceChildren(
      ...msgs.map((m, i) =>
        message(m, i === msgs.length - 1 ? () => generate(true) : null),
      ),
    );
    $("welcome").hidden = msgs.length > 0;
    drawDocs(docs);
    scrollEnd();
  } finally {
    setBusy(wasBusy);
  }
}
function scrollEnd() {
  $("scroll").scrollTop = $("scroll").scrollHeight;
}
$("newChat").onclick = () => select().catch((e) => toast(e.message));
$("search").oninput = drawChats;
function drawDocs(docs) {
  $("count").textContent = docs.length;
  $("documents").replaceChildren();
  if (!docs.length)
    $("documents").append(el("p", "В этом чате пока нет документов."));
  docs.forEach((d) => {
    const node = el("div", undefined, "doc");
    node.append(
      el("strong", d.original_name),
      el(
        "small",
        (d.status === "ready" ? "Готов" : "Индексируется") +
          " · " +
          (d.file_size / 1024).toFixed(0) +
          " КБ · " +
          d.page_count +
          " стр. · " +
          d.chunk_count +
          " фрагм.",
      ),
    );
    if (d.status === "ready") node.append(pdfLink(d.id));
    node.append(
      action("Удалить", async () => {
        if (busy || !confirm("Удалить «" + d.original_name + "»?")) return;
        await api("/documents/" + d.id, "DELETE");
        await select(active);
      }),
    );
    $("documents").append(node);
  });
}
$("openDocs").onclick = () => $("drawer").showModal();
$("drop").onclick = $("attach").onclick = () => $("files").click();
async function upload(files) {
  if (!files.length || busy) return;
  if (!$("drawer").open) $("drawer").showModal();
  setBusy(true);
  try {
    for (const file of files) {
      const status = el("p", "Загружается · " + file.name);
      $("documents").prepend(status);
      const poll = setInterval(async () => {
        try {
          const docs = await api(chatPath() + "/documents");
          if (
            docs.some(
              (d) => d.status === "indexing" && d.original_name === file.name,
            )
          )
            status.textContent = "Индексируется · " + file.name;
        } catch {
          /* Ошибку основной загрузки обрабатывает запрос ниже. */
        }
      }, 600);
      try {
        const body = new FormData();
        body.append("file", file);
        await api(chatPath() + "/documents", "POST", body);
        drawDocs(await api(chatPath() + "/documents"));
        toast("Документ готов");
      } catch (e) {
        status.textContent = file.name + " · " + e.message;
        toast(e.message);
      } finally {
        clearInterval(poll);
      }
    }
  } finally {
    $("files").value = "";
    setBusy(false);
  }
}
$("files").onchange = (e) => upload(Array.from(e.target.files));
for (const zone of [$("drop"), document.querySelector("main")]) {
  zone.ondragover = (e) => {
    e.preventDefault();
    zone.classList.add("drag");
  };
  zone.ondragleave = () => zone.classList.remove("drag");
  zone.ondrop = (e) => {
    e.preventDefault();
    zone.classList.remove("drag");
    upload([...e.dataTransfer.files]);
  };
}
document.querySelectorAll("[data-question]").forEach(
  (n) =>
    (n.onclick = () => {
      $("question").value = n.dataset.question;
      $("question").focus();
    }),
);
async function generate(regenerate = false) {
  if (controller) {
    controller.abort();
    return;
  }
  const content = $("question").value.trim();
  if (busy || !active || (!content && !regenerate)) return;
  controller = new AbortController();
  setBusy(true);
  const signal = controller.signal;
  try {
    const response = await fetch(
      "/api" + chatPath() + (regenerate ? "/regenerate" : "/messages"),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: regenerate ? undefined : JSON.stringify({ content }),
        signal,
      },
    );
    if (!response.ok) throw Error((await response.json()).detail);
    $("welcome").hidden = true;
    if (!regenerate) {
      $("question").value = "";
      $("messages").append(
        message({ role: "user", content, created_at: new Date() }, null),
      );
    }
    const node = el("article");
    const progress = el("small", "StudyAI · Формирует ответ…");
    node.append(progress);
    const body = el("div", undefined, "answer");
    node.append(body);
    $("messages").append(node);
    scrollEnd();
    const reader = response.body
      .pipeThrough(new TextDecoderStream())
      .getReader();
    let buffer = "",
      done = false;
    while (true) {
      const packet = await reader.read();
      if (packet.done) break;
      buffer += packet.value;
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) {
        const part = JSON.parse(line);
        if (part.phase === "repair") progress.textContent = "StudyAI · Проверяет ссылки…";
        if (typeof part.html === "string") {
          // Сервер использует тот же Markdown-рендерер и Bleach, что и для истории.
          body.innerHTML = part.html;
          scrollEnd();
        }
        if (part.done) {
          done = true;
          if (part.status === "error") toast(part.message);
        }
      }
    }
    if (!done) throw Error("Поток прерван");
  } catch (e) {
    if (e.name !== "AbortError") toast(e.message);
  } finally {
    controller = null;
    try {
      await listChats();
      await select(active, true);
    } finally {
      setBusy(false);
    }
  }
}
$("composer").onsubmit = (e) => {
  e.preventDefault();
  generate().catch((e) => toast(e.message));
};
$("question").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!busy) $("composer").requestSubmit();
  }
};
function showProvider() {
  const local = $("provider").value === "ollama";
  $("check").disabled = $("provider").value !== config.provider;
  $("check").title = $("check").disabled
    ? "Сначала сохраните выбранного провайдера"
    : "";
  $("providerInfo").textContent = local
    ? config.ollama_model + " · Обработка на этом компьютере"
    : config.cloud_model +
      " · Вопрос, история и фрагменты PDF передаются внешнему провайдеру.";
}
function showConfig() {
  $("provider").value = config.provider;
  $("topK").value = config.top_k;
  $("temperature").value = config.temperature;
  $("appearance").value = document.documentElement.dataset.theme;
  showProvider();
  $("model").textContent =
    config.provider === "ollama" ? config.ollama_model : config.cloud_model;
  $("uploadHint").textContent =
    "Перетащите файлы сюда · до " + config.max_file_mb + " МБ каждый";
}
$("prefs").onclick = () => {
  showConfig();
  $("settings").showModal();
};
$("provider").onchange = showProvider;
async function connection(report = false) {
  $("connection").textContent = "Проверка…";
  const result = await api("/settings/test-connection", "POST");
  $("connection").textContent = result.online
    ? "Модель подключена"
    : "Модель недоступна";
  $("connection").title = result.detail;
  $("lamp").classList.toggle("on", result.online);
  if (report) toast(result.detail);
}
$("check").onclick = () => connection(true).catch((e) => toast(e.message));
$("config").onsubmit = async (e) => {
  e.preventDefault();
  try {
    config = await api("/settings", "PATCH", {
      provider: $("provider").value,
      top_k: Number($("topK").value),
      temperature: Number($("temperature").value),
    });
    theme($("appearance").value);
    showConfig();
    $("settings").close();
    toast("Настройки сохранены");
    await connection();
  } catch (error) {
    toast(error.message);
  }
};
async function init() {
  config = await api("/settings");
  showConfig();
  await listChats();
  await select(
    chats.find((c) => c.id === localStorage.getItem("study-chat"))?.id ||
      chats[0]?.id,
  );
  await connection();
}
init().catch((e) => toast(e.message));
