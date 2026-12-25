const STORAGE_KEY = "contextly-chats";

const sidebar = document.querySelector("#sidebar");
const scrim = document.querySelector("#scrim");
const historyEl = document.querySelector("#history");
const thread = document.querySelector("#thread");
const question = document.querySelector("#question");
const composer = document.querySelector("#composer");
const sendBtn = document.querySelector("#send");
const dialog = document.querySelector("#upload-dialog");
const fileInput = document.querySelector("#file-input");
const uploadGo = document.querySelector("#upload-go");
const uploadLog = document.querySelector("#upload-log");
const drop = document.querySelector("#drop");
const libraryEl = document.querySelector("#library");
const chunkCount = document.querySelector("#chunk-count");
const providerEl = document.querySelector("#provider");

let chats = loadChats();
let currentId = chats[0]?.id || createChat().id;
let pendingFiles = [];
let busy = false;
let uploading = false;

function loadChats() {
  try {
    const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function saveChats() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(chats));
}

function createChat() {
  const chat = {
    id: crypto.randomUUID(),
    title: "New chat",
    updatedAt: Date.now(),
    messages: [],
  };
  chats.unshift(chat);
  saveChats();
  return chat;
}

function currentChat() {
  return chats.find((chat) => chat.id === currentId) || chats[0];
}

function openUpload() {
  pendingFiles = [];
  fileInput.value = "";
  uploadLog.replaceChildren();
  uploadGo.disabled = true;
  dialog.showModal();
}

document.querySelector("#attach").addEventListener("click", openUpload);
document.querySelector("#new-chat").addEventListener("click", () => {
  currentId = createChat().id;
  closeSidebar();
  render();
  question.focus();
});

document.querySelector("#menu").addEventListener("click", () => {
  sidebar.classList.add("open");
  scrim.hidden = false;
});

scrim.addEventListener("click", closeSidebar);

function closeSidebar() {
  sidebar.classList.remove("open");
  scrim.hidden = true;
}

fileInput.addEventListener("change", () => stageFiles(fileInput.files));

["dragover", "dragenter"].forEach((name) => {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.add("over");
  });
});

["dragleave", "drop"].forEach((name) => {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.remove("over");
  });
});

drop.addEventListener("drop", (event) => {
  stageFiles(event.dataTransfer.files);
});

function stageFiles(list) {
  const next = [...(list || [])].filter((file) => file && file.name);
  pendingFiles = next;
  uploadGo.disabled = next.length === 0 || uploading;
  uploadLog.replaceChildren();
  next.forEach((file) => uploadLog.append(logLine(file.name, "ready")));
}

uploadGo.addEventListener("click", async () => {
  if (!pendingFiles.length || uploading) return;
  uploading = true;
  uploadGo.disabled = true;
  const files = pendingFiles;
  pendingFiles = [];
  const rows = [...uploadLog.children];
  const jobs = [];
  for (const [index, file] of files.entries()) {
    const row = rows[index];
    setStatus(row, "uploading");
    try {
      const body = new FormData();
      body.append("file", file, file.name);
      const response = await fetch("/ingest", { method: "POST", body });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail = payload.detail || "Could not ingest this file";
        mark(row, "bad", typeof detail === "string" ? detail : "Rejected");
        continue;
      }
      setStatus(row, payload.status);
      jobs.push(followJob(payload.status_url, row));
    } catch {
      mark(row, "bad", "Network error");
    }
  }
  await Promise.all(jobs);
  uploading = false;
  uploadGo.disabled = pendingFiles.length === 0;
  await refreshLibrary();
});

async function followJob(url, row) {
  let misses = 0;
  for (let wait = 300; ; wait = Math.min(wait * 1.5, 5000)) {
    await new Promise((resolve) => setTimeout(resolve, wait));
    let job;
    try {
      const response = await fetch(url);
      if (response.status === 404) {
        mark(row, "bad", "The server lost track of this upload. Add it again.");
        return;
      }
      if (!response.ok) throw new Error(String(response.status));
      job = await response.json();
      misses = 0;
    } catch {
      misses += 1;
      if (misses < 10) continue;
      mark(row, "bad", "Could not check on this upload");
      return;
    }
    if (job.status === "failed") {
      mark(row, "bad", job.error?.message || "Could not ingest this file");
      return;
    }
    if (job.status === "succeeded") {
      mark(row, "ok", outcomeText(job));
      return;
    }
    setStatus(row, job.status);
  }
}

function outcomeText(job) {
  if (job.outcome === "unchanged") return "already up to date";
  if (job.outcome === "superseded") return "replaced by a newer change";
  return `${job.chunks_written} chunk${job.chunks_written === 1 ? "" : "s"}`;
}

function setStatus(row, text) {
  row.querySelector("em").textContent = text;
}

function logLine(name, status) {
  const li = document.createElement("li");
  li.dataset.name = name;
  const label = document.createElement("span");
  label.textContent = name;
  const state = document.createElement("em");
  state.textContent = status;
  li.append(label, state);
  return li;
}

function mark(row, kind, text) {
  row.className = kind;
  row.querySelector("em").textContent = text;
}

composer.addEventListener("submit", (event) => {
  event.preventDefault();
  ask();
});

question.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    ask();
  }
});

question.addEventListener("input", () => {
  question.style.height = "auto";
  question.style.height = `${Math.min(question.scrollHeight, 160)}px`;
});

async function ask() {
  const text = question.value.trim();
  if (!text || busy) return;
  const chat = currentChat();
  chat.messages.push({ role: "user", content: text });
  if (chat.title === "New chat") {
    chat.title = text.length > 42 ? `${text.slice(0, 42)}…` : text;
  }
  chat.updatedAt = Date.now();
  chats = [chat, ...chats.filter((item) => item.id !== chat.id)];
  saveChats();
  question.value = "";
  question.style.height = "auto";
  render();

  busy = true;
  sendBtn.disabled = true;
  const pending = document.createElement("article");
  pending.className = "bubble assistant pending";
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = "Contextly";
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = "Searching your documents…";
  pending.append(who, body);
  thread.append(pending);
  thread.scrollTop = thread.scrollHeight;

  try {
    const response = await fetch("/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: text }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      chat.messages.push({
        role: "error",
        content: payload.detail || "The query failed.",
      });
    } else {
      chat.messages.push({
        role: "assistant",
        content: payload.answer || "No. The indexed documents do not contain information about that.",
        citations: payload.citations || [],
      });
    }
  } catch {
    chat.messages.push({ role: "error", content: "Could not reach the server." });
  }
  chat.updatedAt = Date.now();
  saveChats();
  busy = false;
  sendBtn.disabled = false;
  render();
}

function sourceCard(citation) {
  const card = document.createElement("div");
  card.className = "source";
  if (typeof citation === "string") {
    const label = document.createElement("strong");
    label.textContent = citation;
    card.append(label);
    return card;
  }
  const label = document.createElement("strong");
  label.textContent = citation.label || citation.source || "Source";
  const meta = document.createElement("span");
  const pages = pageLabel(citation);
  meta.textContent = pages ? `${citation.source || "document"} · ${pages}` : citation.source || "";
  const passage = document.createElement("p");
  passage.textContent = citation.text || "";
  card.append(label, meta, passage);
  return card;
}

function pageLabel(citation) {
  const start = Number(citation.page_start || 0);
  const end = Number(citation.page_end || 0);
  if (!start && !end) return "";
  if (!end || start === end) return `page ${start || end}`;
  return `pages ${start}–${end}`;
}

function render() {
  const chat = currentChat();
  historyEl.replaceChildren();
  if (!chats.length) {
    const note = document.createElement("p");
    note.className = "empty-note";
    note.textContent = "No chats yet.";
    historyEl.append(note);
  }
  chats.forEach((item) => {
    const row = document.createElement("div");
    row.className = item.id === currentId ? "chat-row active" : "chat-row";
    const open = document.createElement("button");
    open.type = "button";
    open.className = "open";
    open.textContent = item.title;
    open.addEventListener("click", () => {
      currentId = item.id;
      closeSidebar();
      render();
    });
    const dropChat = document.createElement("button");
    dropChat.type = "button";
    dropChat.className = "drop-chat";
    dropChat.setAttribute("aria-label", `Delete ${item.title}`);
    dropChat.textContent = "×";
    dropChat.addEventListener("click", () => {
      chats = chats.filter((entry) => entry.id !== item.id);
      if (!chats.length) currentId = createChat().id;
      else if (currentId === item.id) currentId = chats[0].id;
      saveChats();
      render();
    });
    row.append(open, dropChat);
    historyEl.append(row);
  });

  thread.replaceChildren();
  if (!chat || chat.messages.length === 0) {
    const welcome = document.createElement("div");
    welcome.className = "welcome";
    const heading = document.createElement("h2");
    heading.textContent = "Ask your company brain";
    const copy = document.createElement("p");
    copy.textContent = "Add a PDF or text file, then ask a question. Answers stay inside the documents you uploaded.";
    const button = document.createElement("button");
    button.className = "add-docs";
    button.type = "button";
    button.textContent = "Add docs";
    button.addEventListener("click", openUpload);
    welcome.append(heading, copy, button);
    thread.append(welcome);
    return;
  }

  chat.messages.forEach((message) => {
    const article = document.createElement("article");
    article.className = `bubble ${message.role}`;
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = message.role === "user" ? "You" : "Contextly";
    const body = document.createElement("div");
    body.className = "body";
    body.textContent = message.content;
    article.append(who, body);
    if (message.citations?.length) {
      const sources = document.createElement("details");
      sources.className = "sources";
      const summary = document.createElement("summary");
      const count = message.citations.length;
      summary.textContent = `Sources (${count})`;
      sources.append(summary);
      message.citations.forEach((citation) => sources.append(sourceCard(citation)));
      article.append(sources);
    }
    thread.append(article);
  });
  thread.scrollTop = thread.scrollHeight;
}

async function refreshLibrary() {
  try {
    const [docs, health] = await Promise.all([
      fetch("/documents").then((response) => response.json()),
      fetch("/health").then((response) => response.json()),
    ]);
    const documents = docs.documents || [];
    const chunks = docs.chunks ?? health.chunks ?? 0;
    chunkCount.textContent = `${chunks} chunk${chunks === 1 ? "" : "s"}`;
    if (health.embedding_provider) providerEl.textContent = health.embedding_provider;
    libraryEl.replaceChildren();
    if (!documents.length) {
      const empty = document.createElement("li");
      empty.className = "empty-note";
      empty.textContent = "No documents yet.";
      libraryEl.append(empty);
      return;
    }
    documents.forEach((doc) => {
      const li = document.createElement("li");
      li.className = "doc-row";
      const meta = document.createElement("div");
      const name = document.createElement("strong");
      name.textContent = doc.source;
      const detail = document.createElement("span");
      detail.textContent = `${doc.file_type || "file"} · ${doc.chunks} chunks`;
      meta.append(name, detail);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Remove";
      remove.addEventListener("click", async () => {
        await fetch(`/documents/${encodeURIComponent(doc.source)}`, { method: "DELETE" });
        refreshLibrary();
      });
      li.append(meta, remove);
      libraryEl.append(li);
    });
  } catch {
    chunkCount.textContent = "offline";
  }
}

render();
refreshLibrary();
