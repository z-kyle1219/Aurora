import { setupLearning } from "./learning.js";

const api = "api/v1/sessions";
const byId = (id) => document.getElementById(id);
const history = byId("history");
const transcript = byId("transcript");
const messages = byId("messages");
const welcome = byId("welcome");
const composer = byId("composer");
const question = byId("question");
const send = byId("send");
const imageFile = byId("image-file");
const imageSelection = byId("image-selection");
const status = byId("status");
const menu = byId("menu");
const chatTitle = byId("chat-title");
const newChat = byId("new-chat");
const examples = [...document.querySelectorAll("[data-question]")];
let sessions = [];
let active = null;
let busy = false;
let sendBolt = null;
let needsReload = false;
let turns = [];
let historyLoad = null;
const learning = setupLearning({ request, element, toggleMenu, transcript, composer, openChat });
const cachedHistories = new Map();
const pendingReplies = new Map();
const failedReplies = new Map();
const unseenSessions = new Set();

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

const SVG_NS = "http://www.w3.org/2000/svg";

function boltIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "6 0 9 20");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute("d", "M12.6 1.5 L7 11.2 L10.1 11.2 L7.6 18.5 L13.9 8.3 L10.4 8.3 Z");
  svg.append(path);
  return svg;
}

function appendMath(parent, source, original, displayMode = false) {
  const node = element(displayMode ? "div" : "span", displayMode ? "math-display" : "");
  try {
    window.katex.render(source, node, { displayMode, output: "mathml", trust: false });
  } catch {
    node.textContent = original;
  }
  parent.append(node);
}

function appendInlineMarkdown(parent, text) {
  const pattern = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\([^\s)]+\)|\\\(.+?\\\)|(?<![\\$])\$(?![\s$])(?:\\.|[^\\$\n])+?(?<!\s)\$(?!\$))/g;
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    parent.append(document.createTextNode(text.slice(cursor, match.index)));
    const token = match[0];
    if (token.startsWith("**")) {
      const strong = element("strong");
      appendInlineMarkdown(strong, token.slice(2, -2));
      parent.append(strong);
    } else if (token.startsWith("`")) {
      parent.append(element("code", "", token.slice(1, -1)));
    } else if (token.startsWith("$") || token.startsWith("\\(")) {
      const delimiterLength = token.startsWith("$") ? 1 : 2;
      appendMath(parent, token.slice(delimiterLength, -delimiterLength), token);
    } else {
      const split = token.indexOf("](");
      const href = token.slice(split + 2, -1);
      let url;
      try {
        url = new URL(href, window.location.href);
      } catch {
        url = null;
      }
      if (url && ["http:", "https:", "mailto:"].includes(url.protocol)) {
        const link = element("a", "", token.slice(1, split));
        link.href = url.href;
        if (url.protocol !== "mailto:") {
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
        parent.append(link);
      } else {
        parent.append(document.createTextNode(token));
      }
    }
    cursor = match.index + token.length;
  }
  parent.append(document.createTextNode(text.slice(cursor)));
}

function tableCells(line) {
  if (!line) return [];
  const row = line.trim().replace(/^\\(?=\|)/, "").replace(/\|\\$/, "|");
  if (!/(?<!\\)\|/.test(row)) return [];
  return row.replace(/^\||(?<!\\)\|$/g, "").split(/(?<!\\)\|/)
    .map((cell) => cell.trim().replace(/\\\|/g, "|"));
}

function renderMarkdown(text) {
  const fragment = document.createDocumentFragment();
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let paragraph = [];
  let list = null;

  const flushParagraph = () => {
    if (!paragraph.length) return;
    const node = element("p");
    appendInlineMarkdown(node, paragraph.join("\n"));
    fragment.append(node);
    paragraph = [];
  };
  const closeList = () => { list = null; };

  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    const fence = line.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
    if (fence) {
      flushParagraph();
      closeList();
      const marker = fence[1];
      const closingFence = new RegExp(`^ {0,3}${marker[0]}{${marker.length},}[ \\t]*$`);
      const code = [];
      while (++index < lines.length && !closingFence.test(lines[index])) code.push(lines[index]);
      const pre = element("pre");
      pre.append(element("code", "", code.join("\n")));
      fragment.append(pre);
      continue;
    }
    const formula = line.match(/^\s*(\$\$|\\\[)(.*)$/);
    if (formula) {
      const closing = formula[1] === "$$" ? "$$" : "\\]";
      let end = index;
      while (end < lines.length && !(end === index ? formula[2] : lines[end]).trimEnd().endsWith(closing)) {
        end += 1;
      }
      if (end < lines.length) {
        flushParagraph();
        closeList();
        const parts = [formula[2], ...lines.slice(index + 1, end + 1)];
        parts[parts.length - 1] = parts.at(-1).trimEnd().slice(0, -closing.length);
        appendMath(fragment, parts.join("\n").trim(), lines.slice(index, end + 1).join("\n"), true);
        index = end;
        continue;
      }
    }
    if (!line.trim()) {
      flushParagraph();
      closeList();
      continue;
    }
    const columns = tableCells(line);
    const separators = columns.length ? tableCells(lines[index + 1]) : [];
    if (columns.length && columns.length === separators.length
        && separators.every((cell) => /^:?-{3,}:?$/.test(cell))) {
      flushParagraph();
      closeList();
      const wrapper = element("div", "message-table");
      const table = element("table");
      const head = element("thead");
      const body = element("tbody");
      const appendRow = (section, cells, tag) => {
        const row = element("tr");
        for (const [column, separator] of separators.entries()) {
          const cell = element(tag);
          if (tag === "th") cell.scope = "col";
          if (separator.endsWith(":")) {
            cell.className = separator.startsWith(":") ? "align-center" : "align-right";
          }
          appendInlineMarkdown(cell, cells[column] ?? "");
          row.append(cell);
        }
        section.append(row);
      };
      appendRow(head, columns, "th");
      index += 1;
      while (index + 1 < lines.length) {
        const cells = tableCells(lines[index + 1]);
        if (!cells.length) break;
        appendRow(body, cells, "td");
        index += 1;
      }
      table.append(head, body);
      wrapper.append(table);
      fragment.append(wrapper);
      continue;
    }
    const heading = line.match(/^ {0,3}(#{1,6})[ \t]+(.+)$/);
    if (heading) {
      flushParagraph();
      closeList();
      const node = element(`h${Math.min(heading[1].length + 1, 4)}`);
      appendInlineMarkdown(node, heading[2]);
      fragment.append(node);
      continue;
    }
    const item = line.match(/^\s*(?:[-*+]|(\d{1,9})[.)])[ \t]+(.+)$/);
    if (item) {
      flushParagraph();
      const tag = item[1] === undefined ? "ul" : "ol";
      if (!list || list.tagName.toLowerCase() !== tag) {
        list = element(tag);
        if (tag === "ol") list.start = Number(item[1]);
        fragment.append(list);
      }
      const node = element("li");
      appendInlineMarkdown(node, item[2]);
      list.append(node);
      continue;
    }
    const quote = line.match(/^>\s?(.*)$/);
    if (quote) {
      flushParagraph();
      closeList();
      const node = element("blockquote");
      appendInlineMarkdown(node, quote[1]);
      fragment.append(node);
      continue;
    }
    if (/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      flushParagraph();
      closeList();
      fragment.append(element("hr"));
      continue;
    }
    closeList();
    paragraph.push(line);
  }
  flushParagraph();
  return fragment;
}

function setBusy(value, message = "") {
  busy = value;
  updateControls(message);
}

function updateControls(message = "") {
  const answering = pendingReplies.has(active);
  const blocked = busy || Boolean(historyLoad) || answering || needsReload;
  status.textContent = message;
  newChat.disabled = busy;
  send.disabled = blocked;
  imageFile.disabled = blocked;
  for (const button of messages.querySelectorAll(".confirm-description")) button.disabled = blocked;
  question.readOnly = blocked;
  for (const button of examples) button.disabled = blocked;
  syncSendState();
  renderHistory();
}

function syncSendState() {
  const active = Boolean(selectedImage) || question.value.trim().length > 0;
  if (send) send.classList.toggle("armed", active);
  if (sendBolt) sendBolt.setArmed(active);
}

async function request(url, options) {
  const response = await fetch(url, options);
  if (response.status === 401) window.location.replace("login");
  if (response.status === 204) return;
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(body.error?.message || "请求失败");
    error.code = body.error?.code;
    throw error;
  }
  return body;
}

function messagePath(id) {
  return `${api}/${encodeURIComponent(id)}/messages`;
}

async function streamReply(id, content, imageId, onDelta) {
  const response = await fetch(`${messagePath(id)}/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, image_id: imageId }),
  });
  if (response.status === 401) window.location.replace("login");
  if (!response.ok) {
    const body = await response.json();
    const error = new Error(body.error?.message || "请求失败");
    error.code = body.error?.code;
    throw error;
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error("回复流提前结束");
      buffer += value;
      let end;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        const frame = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        if (!frame.startsWith("data: ")) continue;
        const event = JSON.parse(frame.slice(6));
        if (event.type === "delta") onDelta(event.text);
        if (event.type === "done") return event.reply;
        if (event.type === "error") {
          const error = new Error(event.error.message);
          error.code = event.error.code;
          if (error.code === "authentication_required") window.location.replace("login");
          throw error;
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

let selectedImage = null;
let previewUrl = null;

function setSelectedImage(file) {
  if (previewUrl) {
    URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  }
  selectedImage = file;
  imageSelection.replaceChildren();
  imageSelection.hidden = !file;
  imageSelection.closest(".input-row")?.classList.toggle("has-image", Boolean(file));
  syncSendState();
  if (!file) return;
  previewUrl = URL.createObjectURL(file);
  const chip = element("div", "attachment");
  const preview = element("img");
  preview.src = previewUrl;
  preview.alt = file.name;
  preview.title = file.name;
  const remove = element("button", "attachment-remove", "×");
  remove.type = "button";
  remove.setAttribute("aria-label", `移除图片：${file.name}`);
  remove.addEventListener("click", () => {
    imageFile.value = "";
    setSelectedImage(null);
    question.focus();
  });
  chip.append(preview, remove);
  imageSelection.append(chip);
}

function clearImage() {
  imageFile.value = "";
  setSelectedImage(null);
}

function readImage(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("无法读取图片"));
    reader.readAsDataURL(file);
  });
}

function toggleMenu(open) {
  byId("sidebar").classList.toggle("open", open);
  menu.setAttribute("aria-expanded", String(open));
}

function renderHistory() {
  closeSessionMenu();
  history.replaceChildren();
  for (const session of sessions) {
    const pending = pendingReplies.get(session.session_id);
    const title = session.title || "新对话";
    const button = element("button");
    button.append(element("span", "history-title", title));
    button.disabled = busy;
    button.title = title;
    if (session.session_id === active) button.setAttribute("aria-current", "true");
    button.addEventListener("click", () => {
      openChat(session.session_id).catch((error) => { console.error("打开会话失败", error); });
    });
    const more = element("button", "history-more");
    more.type = "button";
    more.append(boltIcon());
    more.disabled = busy;
    more.setAttribute("aria-label", `会话操作：${title}`);
    more.setAttribute("aria-haspopup", "menu");
    more.setAttribute("aria-expanded", "false");
    more.classList.toggle("live", Boolean(pending));
    more.classList.toggle("lit", !pending && unseenSessions.has(session.session_id));
    more.addEventListener("click", (event) => {
      event.stopPropagation();
      openSessionMenu(session, more);
    });
    const row = element("div", "history-row");
    row.dataset.sessionId = session.session_id;
    row.append(button, more);
    history.append(row);
  }
}

let sessionMenu = null;
let sessionMenuOwner = null;
let sessionMenuCleanup = null;

function closeSessionMenu() {
  if (sessionMenu) sessionMenu.remove();
  sessionMenu = null;
  sessionMenuOwner = null;
  if (sessionMenuCleanup) {
    sessionMenuCleanup();
    sessionMenuCleanup = null;
  }
}

function openSessionMenu(session, anchor) {
  if (sessionMenuOwner === session.session_id) {
    closeSessionMenu();
    return;
  }
  closeSessionMenu();
  sessionMenuOwner = session.session_id;

  const menu = element("div", "session-menu");
  menu.setAttribute("role", "menu");

  const addItem = (label, danger, run) => {
    const item = element("button", danger ? "session-menu-item danger" : "session-menu-item", label);
    item.type = "button";
    item.setAttribute("role", "menuitem");
    item.addEventListener("click", () => {
      closeSessionMenu();
      run();
    });
    menu.append(item);
  };

  addItem("重命名", false, () => startRename(session));
  addItem(session.pinned ? "取消置顶" : "置顶", false, () => togglePinned(session));
  menu.append(element("div", "session-menu-sep"));
  addItem("删除", true, () => confirmDeleteChat(session, anchor));

  anchor.setAttribute("aria-expanded", "true");
  document.body.append(menu);

  const rect = anchor.getBoundingClientRect();
  const width = menu.offsetWidth || 168;
  menu.style.top = `${Math.round(rect.bottom + 6)}px`;
  menu.style.left = `${Math.round(Math.min(rect.right - width, window.innerWidth - width - 8))}px`;

  const onPointer = (event) => {
    if (menu.contains(event.target) || anchor.contains(event.target)) return;
    closeSessionMenu();
  };
  const onKey = (event) => {
    if (event.key === "Escape") closeSessionMenu();
  };
  const onScroll = () => closeSessionMenu();
  document.addEventListener("pointerdown", onPointer, true);
  document.addEventListener("keydown", onKey);
  window.addEventListener("scroll", onScroll, true);

  sessionMenuCleanup = () => {
    document.removeEventListener("pointerdown", onPointer, true);
    document.removeEventListener("keydown", onKey);
    window.removeEventListener("scroll", onScroll, true);
    anchor.setAttribute("aria-expanded", "false");
  };
  sessionMenu = menu;
}

function patchSession(id, body) {
  return request(`${api}/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function startRename(session) {
  const row = history.querySelector(`[data-session-id="${session.session_id}"]`);
  const titleButton = row?.querySelector("button");
  if (!titleButton) return;

  const input = element("input", "history-rename");
  input.value = session.title || "";
  input.maxLength = 60;
  input.setAttribute("aria-label", "重命名会话");
  titleButton.replaceWith(input);
  input.focus();
  input.select();

  let settled = false;
  const finish = async (commit) => {
    if (settled) return;
    settled = true;
    const value = input.value.trim();
    if (!commit || !value || value === session.title) {
      renderHistory();
      return;
    }
    try {
      await patchSession(session.session_id, { title: value });
      session.title = value;
    } catch (error) {
      status.textContent = error.code ? error.message : "重命名失败，请重试";
    }
    renderHistory();
  };

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      finish(true);
    } else if (event.key === "Escape") {
      event.preventDefault();
      finish(false);
    }
  });
  input.addEventListener("blur", () => { finish(true); });
}

async function togglePinned(session) {
  if (busy) return;
  try {
    await patchSession(session.session_id, { pinned: !session.pinned });
    const data = await request(api);
    sessions = data.sessions ?? [];
  } catch (error) {
    status.textContent = error.code ? error.message : "置顶失败，请重试";
    return;
  }
  renderHistory();
}

function renderMessage(turn, previous) {
  const assistant = turn.role === "assistant";
  const article = element("article", assistant ? "message assistant" : "message user");
  if (assistant) {
    const label = element("header");
    const avatar = element("span", "avatar");
    avatar.setAttribute("aria-hidden", "true");
    avatar.append(element("i"), element("b"));
    label.append(avatar, document.createTextNode("Aurora"));
    article.append(label);
  }
  const body = element("div", "message-body");
  const content = assistant ? turn.content : turn.display_content ?? turn.content;
  if (assistant) {
    body.append(renderMarkdown(content));
  } else {
    body.textContent = content;
    if (turn.image) {
      const image = element("img", "message-image");
      image.src = turn.image;
      image.alt = "上传的电路图片";
      body.prepend(image);
    }
  }
  article.append(body);
  if (assistant && !turn.kind && previous?.role === "user" && !previous.kind) {
    const record = element("button", "learning-capture", "记录这次发现");
    record.type = "button";
    record.addEventListener("click", () => learning.capture(previous, turn));
    article.append(record);
  }
  if (turn.kind === "image_description" && !turn.confirmed) {
    const confirm = element("button", "confirm-description", "使用这张图");
    confirm.type = "button";
    confirm.addEventListener("click", () => {
      void submitText(question.value, { restore: true, imageId: turn.image_id });
    });
    article.append(confirm);
  }
  if (assistant && turn.retrieval_sources?.length) {
    const details = element("details");
    const list = element("ul");
    for (const { source, heading } of turn.retrieval_sources) {
      list.append(element("li", "", heading ? `${heading} · ${source}` : source));
    }
    details.append(element("summary", "", `检索资料（${turn.retrieval_sources.length}）`), list);
    article.append(details);
  }
  if (content.trim()) {
    const copy = element("button", "message-copy");
    copy.type = "button";
    copy.title = "复制";
    copy.setAttribute("aria-label", "复制");
    copy.setAttribute("aria-live", "polite");
    let reset;
    copy.addEventListener("click", async () => {
      clearTimeout(reset);
      let label;
      try {
        await navigator.clipboard.writeText(content);
        label = "已复制";
      } catch {
        label = "复制失败";
      }
      copy.title = label;
      copy.setAttribute("aria-label", label);
      reset = setTimeout(() => {
        copy.title = "复制";
        copy.setAttribute("aria-label", "复制");
      }, 1800);
    });
    article.append(copy);
  }
  return article;
}

const PULSE_SIZE = { width: 168, height: 58 };
let stopReplyPulse = null;

function startReplyPulse(canvas) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const { width, height } = PULSE_SIZE;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const lineGrad = ctx.createLinearGradient(0, height * 0.2, 0, height * 0.95);
  lineGrad.addColorStop(0, "#f4faff");
  lineGrad.addColorStop(0.5, "#a9d1ff");
  lineGrad.addColorStop(1, "#4a76ff");

  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const bolts = [];
  const sparks = [];
  let time = 0;
  let spawnIn = 0.35;
  let last = performance.now();
  let frameId = 0;
  let alive = true;

  const smooth = (edge0, edge1, x) => {
    const t = Math.min(1, Math.max(0, (x - edge0) / (edge1 - edge0)));
    return t * t * (3 - 2 * t);
  };

  const waveY = (x) => {
    const center = height * 0.6;
    const amplitude = height * 0.25;
    const period = Math.max(64, width * 0.42);
    const phase = ((((x + time * 22) % period) + period) % period) / period;
    const soft = 0.022;
    const value = 0.55 * (smooth(0.07 - soft, 0.07 + soft, phase) - smooth(0.19 - soft, 0.19 + soft, phase))
      + 0.95 * (smooth(0.35 - soft, 0.35 + soft, phase) - smooth(0.55 - soft, 0.55 + soft, phase))
      + 0.36 * (smooth(0.73 - soft, 0.73 + soft, phase) - smooth(0.84 - soft, 0.84 + soft, phase));
    return center - value * amplitude;
  };

  const arc = (x) => {
    const start = waveY(x);
    const dir = Math.random() < 0.7 ? -1 : 1;
    const reach = 6 + Math.random() * 10;
    const steps = 4;
    let px = 0;
    let py = 0;
    const points = [{ x: 0, y: 0 }];
    for (let i = 0; i < steps; i += 1) {
      px += (Math.random() - 0.5) * 5;
      py += dir * (reach / steps) * (0.7 + Math.random() * 0.7);
      points.push({ x: px, y: py });
    }
    bolts.push({
      x,
      y: start,
      points,
      age: 0,
      life: 0.13 + Math.random() * 0.1,
      seed: Math.random() * 20,
      color: Math.random() < 0.25 ? "#b6a6ff" : "#dbeaff",
    });
    sparks.push({
      x,
      y: start,
      vx: (Math.random() - 0.5) * 40,
      vy: -Math.random() * 36 - 4,
      age: 0,
      life: 0.35 + Math.random() * 0.35,
    });
  };

  const trace = () => {
    ctx.beginPath();
    const step = 2;
    for (let x = -step; x <= width + step; x += step) {
      let y = waveY(x);
      for (const bolt of bolts) {
        const distance = Math.abs(x - bolt.x);
        if (distance < 24) {
          const decay = Math.exp(-distance / 9) * (1 - bolt.age / bolt.life);
          y += Math.sin(distance * 0.9 + time * 36 + bolt.seed) * 1.4 * decay;
        }
      }
      if (x === -step) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
  };

  const render = () => {
    ctx.clearRect(0, 0, width, height);
    ctx.globalCompositeOperation = "lighter";
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.shadowColor = "#5f86ff";

    for (const bolt of bolts) {
      const life = 1 - bolt.age / bolt.life;
      ctx.globalAlpha = Math.min(1, life * 1.5) * (0.45 + 0.55 * Math.random());
      ctx.strokeStyle = bolt.color;
      ctx.lineWidth = 0.9;
      ctx.shadowBlur = 7;
      ctx.beginPath();
      ctx.moveTo(bolt.x + bolt.points[0].x, bolt.y + bolt.points[0].y);
      for (let i = 1; i < bolt.points.length; i += 1) {
        ctx.lineTo(bolt.x + bolt.points[i].x, bolt.y + bolt.points[i].y);
      }
      ctx.stroke();
    }

    ctx.fillStyle = "#d8e8ff";
    for (const dot of sparks) {
      ctx.globalAlpha = Math.max(0, 1 - dot.age / dot.life) * 0.85;
      ctx.beginPath();
      ctx.arc(dot.x, dot.y, 0.8, 0, Math.PI * 2);
      ctx.fill();
    }

    ctx.shadowColor = "#5f86ff";
    ctx.shadowBlur = 28;
    ctx.globalAlpha = 0.1;
    ctx.lineWidth = 15;
    ctx.strokeStyle = "#3a68f5";
    trace();
    ctx.stroke();
    ctx.shadowBlur = 19;
    ctx.globalAlpha = 0.18;
    ctx.lineWidth = 9;
    ctx.strokeStyle = "#4d7dff";
    trace();
    ctx.stroke();
    ctx.shadowBlur = 12;
    ctx.globalAlpha = 0.4;
    ctx.lineWidth = 4.2;
    ctx.strokeStyle = "#7fb2ff";
    trace();
    ctx.stroke();
    ctx.shadowBlur = 6;
    ctx.globalAlpha = 0.92;
    ctx.lineWidth = 2;
    ctx.strokeStyle = lineGrad;
    trace();
    ctx.stroke();
    ctx.shadowBlur = 3;
    ctx.globalAlpha = 1;
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#f7fbff";
    trace();
    ctx.stroke();

    ctx.shadowBlur = 0;
    ctx.globalCompositeOperation = "destination-in";
    const fade = ctx.createLinearGradient(0, 0, width, 0);
    fade.addColorStop(0, "rgba(0,0,0,0)");
    fade.addColorStop(0.14, "rgba(0,0,0,1)");
    fade.addColorStop(0.86, "rgba(0,0,0,1)");
    fade.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = fade;
    ctx.fillRect(0, 0, width, height);
    ctx.globalCompositeOperation = "source-over";
  };

  const tick = (now) => {
    if (!alive) return;
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    time += dt;
    spawnIn -= dt;
    for (let i = bolts.length - 1; i >= 0; i -= 1) {
      if ((bolts[i].age += dt) >= bolts[i].life) bolts.splice(i, 1);
    }
    for (let i = sparks.length - 1; i >= 0; i -= 1) {
      const dot = sparks[i];
      dot.age += dt;
      dot.vy += 30 * dt;
      dot.x += dot.vx * dt;
      dot.y += dot.vy * dt;
      if (dot.age >= dot.life) sparks.splice(i, 1);
    }
    if (spawnIn <= 0) {
      spawnIn = 0.26 + Math.random() * 0.42;
      arc(Math.random() * width);
    }
    render();
    frameId = requestAnimationFrame(tick);
  };

  if (still) render();
  else frameId = requestAnimationFrame(tick);

  return () => {
    alive = false;
    cancelAnimationFrame(frameId);
  };
}

function startSendBolt(canvas) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const size = 20;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(size * dpr);
  canvas.height = Math.round(size * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const bolt = [[12.6, 1.5], [7.0, 11.2], [10.1, 11.2], [7.6, 18.5], [13.9, 8.3], [10.4, 8.3]];
  const arcs = [];
  let armed = false;
  let flash = 0;
  let pulse = 1;
  let flicker = 1;
  let arcTimer = 0;
  let frameId = 0;
  let running = false;
  let last = performance.now();

  const body = ctx.createLinearGradient(6, 1, 15, 19);
  body.addColorStop(0, "#ffffff");
  body.addColorStop(0.45, "#a9d6ff");
  body.addColorStop(1, "#2f6bd8");

  const path = () => {
    ctx.beginPath();
    ctx.moveTo(bolt[0][0], bolt[0][1]);
    for (let i = 1; i < bolt.length; i += 1) ctx.lineTo(bolt[i][0], bolt[i][1]);
    ctx.closePath();
  };

  const paint = () => {
    ctx.clearRect(0, 0, size, size);

    if (armed) {
      ctx.globalCompositeOperation = "lighter";
      ctx.shadowColor = "#3d7bff";
      ctx.shadowBlur = 22;
      ctx.globalAlpha = 0.3 * pulse * flicker;
      ctx.fillStyle = "#2a5fd0";
      path();
      ctx.fill();

      ctx.shadowBlur = 11;
      ctx.globalAlpha = 0.6 * pulse * flicker;
      ctx.fillStyle = "#3f7dff";
      path();
      ctx.fill();
      ctx.shadowBlur = 0;
    }

    ctx.globalCompositeOperation = "source-over";
    ctx.globalAlpha = armed ? flicker : 0.55;
    ctx.fillStyle = armed ? body : "#4b5a6d";
    path();
    ctx.fill();

    ctx.lineJoin = "bevel";
    ctx.lineWidth = 0.7;
    ctx.globalAlpha = armed ? 0.95 * flicker : 0.45;
    ctx.strokeStyle = armed ? "#ecf6ff" : "rgba(160,176,196,.45)";
    path();
    ctx.stroke();

    if (armed && arcs.length) {
      ctx.globalCompositeOperation = "lighter";
      ctx.shadowColor = "#4f8dff";
      ctx.shadowBlur = 7;
      ctx.lineWidth = 1;
      ctx.lineCap = "round";
      ctx.strokeStyle = "#eaf4ff";
      for (const arc of arcs) {
        ctx.globalAlpha = Math.max(0, 1 - arc.age / arc.life);
        ctx.beginPath();
        ctx.moveTo(arc.points[0][0], arc.points[0][1]);
        for (let i = 1; i < arc.points.length; i += 1) ctx.lineTo(arc.points[i][0], arc.points[i][1]);
        ctx.stroke();
      }
      ctx.shadowBlur = 0;
      ctx.lineCap = "butt";
    }

    if (armed && flash > 0) {
      ctx.globalCompositeOperation = "lighter";
      ctx.globalAlpha = flash * 0.7;
      ctx.fillStyle = "#ffffff";
      path();
      ctx.fill();
    }

    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  };

  const spawnArc = () => {
    const origin = bolt[Math.floor(Math.random() * bolt.length)];
    const dir = Math.random() < 0.55 ? -1 : 1;
    let x = origin[0];
    let y = origin[1];
    const points = [[x, y]];
    for (let i = 0; i < 4; i += 1) {
      x += dir * (1.1 + Math.random() * 3.2);
      y += (Math.random() - 0.5) * 3.4;
      points.push([x, y]);
    }
    arcs.push({ points, age: 0, life: 0.1 + Math.random() * 0.12 });
  };

  const loop = (now) => {
    if (!running) return;
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;

    arcTimer -= dt;
    if (arcTimer <= 0) {
      arcTimer = 0.09 + Math.random() * 0.18;
      spawnArc();
      if (Math.random() < 0.45) spawnArc();
      if (Math.random() < 0.2) flash = 1;
    }
    for (let i = arcs.length - 1; i >= 0; i -= 1) {
      if ((arcs[i].age += dt) >= arcs[i].life) arcs.splice(i, 1);
    }
    flash = Math.max(0, flash - dt * 4);
    pulse = 0.9 + 0.1 * Math.sin(now / 190);
    flicker = 0.72 + 0.28 * Math.sin(now / 48);
    if (Math.random() < dt * 6) flicker *= 0.8;

    paint();
    frameId = requestAnimationFrame(loop);
  };

  const start = () => {
    if (running || still) return;
    running = true;
    last = performance.now();
    arcTimer = 0;
    frameId = requestAnimationFrame(loop);
  };

  const stop = () => {
    running = false;
    cancelAnimationFrame(frameId);
  };

  const setArmed = (value) => {
    if (armed === value) return;
    armed = value;
    flash = value && !still ? 1 : 0;
    flicker = 1;
    if (value && !still) {
      start();
    } else {
      stop();
      arcs.length = 0;
    }
    paint();
  };

  paint();
  return { setArmed };
}

const replyTips = [
  "虚短虚断 · 理想运放在负反馈线性区时，两输入端电压近似相等，输入电流近似为零。",
  "反相比例 · 理想运放在线性区时，闭环电压增益是 −R₂/R₁。",
  "同相比例 · 理想运放在线性区时，闭环电压增益是 1 + R₂/R₁。",
  "积分电路 · 相同输入下，RC 越大，反相积分器的输出电压变化越慢。",
  "反相加法 · 各路输入的权重由输入电阻决定，输入电阻越小，权重越大。",
  "微分电路 · 反相微分器的输出与输入变化率成正比，高频噪声也容易被放大。",
  "反馈组态 · 看输出端采样的是电压还是电流，再看输入端是串联还是并联。",
  "深度负反馈 · 环路增益足够大时，闭环增益主要由反馈网络决定。",
  "静态工作点 · 分析晶体管小信号放大前，先确定直流偏置和工作区。",
  "共射放大 · 在中频小信号条件下，集电极输出电压与输入电压反相。",
  "射极跟随器 · 输出取自射极，电压增益接近 1，常用于缓冲。",
  "全波整流 · 50 Hz 交流经全波整流后，主要纹波频率为 100 Hz。",
];
let nextReplyTip = 0;

function createReplyIndicator(label = "正在准备回答") {
  const waiting = element("div", "reply-waiting");
  const box = element("div", "reply-indicator");
  box.setAttribute("aria-hidden", "true");
  let stop = null;
  try {
    const canvas = element("canvas");
    box.append(canvas);
    stop = startReplyPulse(canvas);
  } catch {
    stop = null;
  }
  if (stop) box.classList.add("live");
  else box.replaceChildren();
  const status = element("span", "reply-stage", label);
  status.setAttribute("role", "status");
  const tip = element("span", "reply-tip");
  const rotate = () => {
    tip.textContent = replyTips[nextReplyTip];
    nextReplyTip = (nextReplyTip + 1) % replyTips.length;
  };
  rotate();
  const timer = window.setInterval(rotate, 8000);
  waiting.append(box, status, tip);
  return { node: waiting, stop: () => { stop?.(); window.clearInterval(timer); } };
}

function updateChatTitle() {
  if (!chatTitle) return;
  const session = sessions.find(({ session_id }) => session_id === active);
  const pending = pendingReplies.get(active)?.content;
  chatTitle.textContent = session?.title || (active ? "新对话" : "模电助教");
}

function renderTurns() {
  const pending = pendingReplies.get(active);
  welcome.hidden = active !== null || turns.length > 0 || Boolean(pending);
  if (stopReplyPulse) {
    stopReplyPulse();
    stopReplyPulse = null;
  }
  messages.replaceChildren(...turns.map((turn, index) => renderMessage(turn, turns[index - 1])));
  if (pending) {
    const turn = pending.image
      ? { role: "user", content: pending.content, image: pending.image }
      : { role: "user", content: pending.displayContent ?? pending.content };
    messages.append(renderMessage(turn));
    if (pending.partial) {
      const draft = renderMessage({ role: "assistant", content: "" });
      const body = draft.querySelector(".message-body");
      body.classList.add("streaming-draft");
      body.textContent = pending.partial;
      pending.draft = body;
      messages.append(draft);
    } else {
      const indicator = createReplyIndicator(pending.image ? "正在识别电路图" : "正在准备回答");
      stopReplyPulse = indicator.stop;
      messages.append(indicator.node);
    }
  }
  updateChatTitle();
  transcript.scrollTop = transcript.scrollHeight;
}

function selectChat(id) {
  active = id;
  window.history.replaceState({ ...window.history.state, auroraSessionId: id }, "");
}

async function openChat(id) {
  if (busy) return;
  learning.close();
  toggleMenu(false);
  if (active !== id) question.value = "";
  clearImage();
  unseenSessions.delete(id);
  selectChat(id);
  needsReload = false;
  const cached = pendingReplies.get(id)?.history ?? cachedHistories.get(id);
  const load = cached ? null : {};
  turns = cached ?? [];
  renderTurns();
  historyLoad = load;
  updateControls();
  let feedback = "";
  try {
    const saved = cached ?? (await request(messagePath(id))).messages;
    if (active !== id || historyLoad !== load) return;
    cachedHistories.set(id, saved);
    turns = saved;
    const failure = failedReplies.get(id);
    if (failure) {
      feedback = failure.message;
      if (failure.restore && saved[failure.offset]?.content !== failure.content) {
        question.value = failure.content;
      }
      failedReplies.delete(id);
    }
    renderTurns();
  } catch (error) {
    if (active !== id || historyLoad !== load) return;
    needsReload = true;
    feedback = error.code ? error.message : "无法读取对话，请稍后重试";
  } finally {
    if (active === id && historyLoad === load) {
      historyLoad = null;
      updateControls(feedback);
    }
  }
}

async function createChat() {
  const { session_id } = await request(api, { method: "POST" });
  selectChat(session_id);
  sessions.unshift({ session_id });
  turns = [];
  cachedHistories.set(session_id, turns);
  needsReload = false;
  renderHistory();
  renderTurns();
}

function confirmDeleteChat(session, anchor) {
  if (busy || pendingReplies.has(session.session_id)) return;
  const dialog = byId("delete-dialog");
  byId("delete-description").textContent =
    `这将永久删除“${session.title || "新对话"}”。此操作无法撤销。`;
  dialog.returnValue = "";
  dialog.addEventListener("close", () => {
    if (dialog.returnValue === "delete") void deleteChat(session.session_id);
    else anchor.focus();
  }, { once: true });
  dialog.showModal();
}

async function deleteChat(id) {
  if (busy || pendingReplies.has(id)) return;
  setBusy(true, "正在删除会话…");
  let feedback = "";
  try {
    await request(`${api}/${encodeURIComponent(id)}`, { method: "DELETE" });
  } catch (error) {
    if (error.code !== "session_not_found") {
      setBusy(false, error.code ? error.message : "无法确认删除结果，请刷新页面查看");
      return;
    }
    feedback = "该会话已不存在";
  }
  sessions = sessions.filter(({ session_id }) => session_id !== id);
  failedReplies.delete(id);
  cachedHistories.delete(id);
  unseenSessions.delete(id);
  if (active === id) {
    selectChat(null);
    historyLoad = null;
    turns = [];
    question.value = "";
    clearImage();
    needsReload = false;
    renderTurns();
  }
  renderHistory();
  setBusy(false, feedback);
  newChat.focus();
}

newChat.addEventListener("click", () => {
  if (busy) return;
  learning.close();
  toggleMenu(false);
  selectChat(null);
  historyLoad = null;
  turns = [];
  needsReload = false;
  clearImage();
  question.value = "";
  renderTurns();
  updateControls();
  question.focus();
});

question.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  composer.requestSubmit();
});

question.addEventListener("input", syncSendState);

async function submitText(content, { restore = false, imageId } = {}) {
  if (busy || historyLoad || pendingReplies.has(active) || needsReload || (!imageId && !content.trim())) return;
  if (!active) {
    setBusy(true);
    try {
      await createChat();
    } catch (error) {
      if (restore) question.value = content;
      setBusy(false, error.code ? error.message : "无法创建对话，请稍后重试");
      return;
    }
    busy = false;
  }
  const id = active;
  const displayContent = imageId ? content.trim() || "确认描述并提问" : content;
  const pending = { content, displayContent, history: turns };
  if (imageId) question.value = "";
  const offset = turns.length;
  pendingReplies.set(id, pending);
  renderTurns();
  updateControls();
  let feedback = "";
  let reload = false;
  let savedTurn = false;
  try {
    const reply = await streamReply(id, content, imageId, (text) => {
      pending.partial = (pending.partial ?? "") + text;
      if (active !== id) return;
      if (!pending.draft?.isConnected) renderTurns();
      else {
        pending.draft.append(document.createTextNode(text));
        transcript.scrollTop = transcript.scrollHeight;
      }
    });
    const { title, image_id: usedImageId, ...message } = reply;
    const session = sessions.find(({ session_id }) => session_id === id);
    if (session && title) session.title = title;
    if (usedImageId) {
      const description = pending.history.find((turn) => turn.image_id === usedImageId && turn.kind === "image_description");
      if (description) description.confirmed = true;
    }
    pending.history.push({ role: "user", content: displayContent }, message);
    savedTurn = true;
  } catch (error) {
    feedback = error.code ? error.message : "请求中断，请重试";
    if (error.code === "service_not_ready") feedback += "，请检查本地课件索引和模型配置";
    if (!error.code) {
      // The answer may have been saved before the connection was interrupted.
      try {
        const { messages: saved } = await request(messagePath(id));
        savedTurn = (saved[offset]?.display_content ?? saved[offset]?.content) === displayContent;
        if (saved.length > offset) {
          feedback = "连接中断，已重新读取会话历史";
        }
        pending.history = saved;
      } catch {
        reload = true;
        feedback = "无法确认发送结果，请重新打开当前会话查看历史";
      }
    }
  } finally {
    pendingReplies.delete(id);
    if (savedTurn) unseenSessions.add(id);
    if (reload) cachedHistories.delete(id);
    else cachedHistories.set(id, pending.history);
    if (active === id) {
      turns = pending.history;
      needsReload = reload;
      if (restore && !savedTurn) question.value = content;
      renderTurns();
      if (!busy) {
        updateControls(feedback);
        question.focus();
      } else {
        renderHistory();
      }
    } else {
      if (feedback) failedReplies.set(id, { message: feedback, content, restore, offset });
      renderHistory();
    }
  }
}

imageFile.addEventListener("change", () => {
  setSelectedImage(imageFile.files[0] ?? null);
});

question.addEventListener("paste", (event) => {
  if (busy || historyLoad || pendingReplies.has(active) || needsReload) return;
  const file = Array.from(event.clipboardData?.files ?? [])
    .find((item) => item.type.startsWith("image/"));
  if (!file) return;
  event.preventDefault();
  imageFile.value = "";
  setSelectedImage(file);
});

composer.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy || historyLoad || pendingReplies.has(active) || needsReload) return;
  const file = selectedImage;
  const content = question.value;
  if (!file) {
    if (!content.trim()) return;
    question.value = "";
    await submitText(content, { restore: true });
    return;
  }
  if (file.size > 5 * 1024 * 1024 || !["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
    status.textContent = "请选择不超过 5 MB 的 PNG、JPEG 或 WebP 图片";
    return;
  }
  setBusy(true);
  let image;
  try {
    image = await readImage(file);
    if (!active) await createChat();
  } catch (error) {
    setBusy(false, error.code ? error.message : "无法发送图片，请重试");
    return;
  }
  const id = active;
  const pending = { content, image, history: turns };
  pendingReplies.set(id, pending);
  clearImage();
  question.value = "";
  renderTurns();
  setBusy(false);
  let feedback = "";
  try {
    await request(`${api}/${encodeURIComponent(id)}/images`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ image, content }),
    });
  } catch (error) {
    feedback = error.code ? error.message : "图片请求中断";
  }
  let reload = false;
  try {
    const { messages: saved } = await request(messagePath(id));
    if (saved.length > pending.history.length && active !== id) unseenSessions.add(id);
    pending.history = saved;
    cachedHistories.set(id, saved);
  } catch {
    reload = true;
    cachedHistories.delete(id);
    feedback = "无法读取识别结果，请重新打开会话";
  }
  pendingReplies.delete(id);
  if (active === id) {
    turns = pending.history;
    needsReload = reload;
    renderTurns();
    updateControls(feedback);
  } else {
    if (feedback) failedReplies.set(id, { message: feedback });
    renderHistory();
  }
});

menu.addEventListener("click", () => toggleMenu(menu.getAttribute("aria-expanded") !== "true"));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && menu.getAttribute("aria-expanded") === "true") {
    toggleMenu(false);
    menu.focus();
  }
});
for (const button of examples) {
  button.addEventListener("click", () => {
    question.value = button.dataset.question;
    syncSendState();
    question.focus();
  });
}

async function start() {
  setBusy(true);
  let feedback = "无法加载登录信息，刷新页面可重试";
  let restoredId;
  try {
    const account = await request("api/v1/auth/me");
    byId("account-name").textContent = account.nickname;
    byId("account-settings").hidden = false;
    feedback = "无法加载历史会话，刷新页面可重试";
    ({ sessions } = await request(api));
    restoredId = window.history.state?.auroraSessionId;
    if (restoredId && !sessions.some(({ session_id }) => session_id === restoredId)) {
      selectChat(null);
      restoredId = null;
    }
    renderHistory();
    feedback = "";
  } catch (error) {
    if (error.code) feedback = error.message;
  } finally {
    setBusy(false, feedback);
  }
  if (restoredId) await openChat(restoredId);
}

const logoutDialog = byId("logout-dialog");
const deleteAccountDialog = byId("delete-account-dialog");
const deleteAccountForm = byId("delete-account-form");
const deleteAccountPassword = byId("delete-account-password");
const deleteAccountStatus = byId("delete-account-status");
const deleteAccountCancel = byId("delete-account-cancel");
const deleteAccountConfirm = byId("delete-account-confirm");
const settingsToggle = byId("settings-toggle");
const settingsActions = byId("settings-actions");

function setSettingsOpen(open) {
  settingsActions.hidden = !open;
  settingsToggle.setAttribute("aria-expanded", String(open));
}
settingsToggle.addEventListener("click", () => setSettingsOpen(settingsActions.hidden));
document.addEventListener("click", (event) => {
  if (!byId("account-settings").contains(event.target)) setSettingsOpen(false);
});
byId("account-settings").addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !settingsActions.hidden) {
    setSettingsOpen(false);
    settingsToggle.focus();
  }
});

let passwordCheck = 0;
let passwordTimer;
function resetPasswordCheck() {
  clearTimeout(passwordTimer);
  passwordCheck += 1;
  deleteAccountConfirm.hidden = true;
  deleteAccountStatus.textContent = "";
}

function passwordRequest(path, password) {
  return request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
}

async function checkDeletePassword() {
  resetPasswordCheck();
  const check = passwordCheck;
  const password = deleteAccountPassword.value;
  if (!password) return;
  try {
    await passwordRequest("api/v1/auth/delete/verify", password);
    if (check === passwordCheck && deleteAccountDialog.open) deleteAccountConfirm.hidden = false;
  } catch (error) {
    if (check === passwordCheck && deleteAccountDialog.open) {
      deleteAccountStatus.textContent = error.code === "route_not_found"
        ? "当前服务版本不支持密码验证，请重启 Aurora 服务后刷新页面。"
        : error.code ? error.message : "密码验证失败，请重试";
    }
  }
}

byId("delete-account").addEventListener("click", () => {
  setSettingsOpen(false);
  resetPasswordCheck();
  deleteAccountDialog.showModal();
});
deleteAccountPassword.addEventListener("input", () => {
  resetPasswordCheck();
  if (deleteAccountPassword.value) passwordTimer = setTimeout(checkDeletePassword, 550);
});
deleteAccountPassword.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    if (deleteAccountConfirm.hidden) void checkDeletePassword();
    else deleteAccountConfirm.focus();
  }
});
deleteAccountCancel.addEventListener("click", () => deleteAccountDialog.close());
deleteAccountDialog.addEventListener("close", () => {
  resetPasswordCheck();
  deleteAccountForm.reset();
  settingsToggle.focus();
});
deleteAccountDialog.addEventListener("cancel", (event) => {
  if (deleteAccountCancel.disabled) event.preventDefault();
});
deleteAccountForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (deleteAccountConfirm.hidden || deleteAccountConfirm.disabled) return;
  deleteAccountConfirm.disabled = true;
  deleteAccountCancel.disabled = true;
  deleteAccountPassword.readOnly = true;
  deleteAccountStatus.textContent = "";
  try {
    await passwordRequest("api/v1/auth/delete", deleteAccountPassword.value);
    window.location.replace("login");
  } catch (error) {
    deleteAccountStatus.textContent = error.code ? error.message : "删除失败，请重试";
  } finally {
    deleteAccountConfirm.disabled = false;
    deleteAccountCancel.disabled = false;
    deleteAccountPassword.readOnly = false;
  }
});
const logoutStatus = byId("logout-status");
const logoutConfirm = byId("logout-confirm");
const logoutCancel = byId("logout-cancel");

byId("logout").addEventListener("click", () => {
  setSettingsOpen(false);
  byId("logout-nickname").textContent = byId("account-name").textContent;
  logoutStatus.textContent = "";
  logoutDialog.showModal();
});
logoutCancel.addEventListener("click", () => logoutDialog.close());
logoutDialog.addEventListener("cancel", (event) => {
  if (logoutConfirm.disabled) event.preventDefault();
});
logoutConfirm.addEventListener("click", async () => {
  logoutConfirm.disabled = true;
  logoutCancel.disabled = true;
  logoutStatus.textContent = "";
  try {
    await request("api/v1/auth/logout", { method: "POST" });
    window.location.replace("login");
  } catch (error) {
    logoutStatus.textContent = error.code ? error.message : "退出失败，请重试";
    logoutConfirm.disabled = false;
    logoutCancel.disabled = false;
  }
});

if (send) {
  const canvas = element("canvas");
  canvas.className = "send-bolt";
  send.replaceChildren(canvas);
  sendBolt = startSendBolt(canvas);
}

start().catch((error) => { console.error("Aurora 初始化失败", error); });
