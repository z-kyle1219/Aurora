const endpoint = "api/v1/learning";
const labels = {
  goal: "学习目标", skill: "知识与技能", task: "实验与任务进度", preference: "学习偏好",
};

export function setupLearning({ request, element, toggleMenu, transcript, composer, chatTitle }) {
  const get = (id) => document.getElementById(id);
  const view = get("learning");
  const entry = get("open-learning");
  const dialog = get("learning-editor");
  const form = get("learning-form");
  const input = get("learning-question");
  const replies = get("learning-replies");
  const feedback = get("learning-form-status");
  const status = get("learning-status");
  const list = get("learning-records");
  const dialogBody = get("learning-dialog-body");
  const dialogStatus = get("learning-dialog-status");
  const dialogRecords = get("learning-dialog-records");
  const submit = form.querySelector('[type="submit"]');
  let pending = false;
  let refreshId = 0;

  async function refresh() {
    const id = ++refreshId;
    try {
      const { records } = await request(endpoint);
      if (id !== refreshId) return;
      list.replaceChildren();
      dialogRecords.replaceChildren();
      status.textContent = "";
      dialogStatus.textContent = "";
      for (const [kind, label] of Object.entries(labels)) {
        const entries = records.filter((record) => record.kind === kind);
        const section = element("section", "learning-section");
        section.append(element("h2", "", label));
        if (!entries.length) section.append(element("p", "learning-meta", "暂无记录"));
        for (const record of entries) {
          const row = element("article", "learning-record");
          const title = record.title || [record.presentation, record.guidance].filter(Boolean).join(" · ") || label;
          row.append(element("h3", "", title));
          const date = new Date(record.updated_at).toLocaleDateString("zh-CN");
          const meta = [record.topic !== title && record.topic, record.status,
            record.due_date && `截止 ${record.due_date}`, `更新于 ${date}`];
          row.append(element("p", "learning-meta", meta.filter(Boolean).join(" · ")));
          if (record.detail) row.append(element("p", "", record.detail));
          if (record.next_step) row.append(element("p", "", `下一步 · ${record.next_step}`));
          if (record.evidence) {
            const source = { correction: "对话中纠正", management: "通过管理更新" }[record.origin] || "从对话提取";
            row.append(element("p", "learning-meta", `${source} · 「${record.evidence}」`));
          }
          section.append(row);
        }
        list.append(section);
        dialogRecords.append(section.cloneNode(true));
      }
    } catch (error) {
      if (id === refreshId) status.textContent = dialogStatus.textContent = error.message;
    }
  }

  function show(open) {
    view.hidden = !open;
    transcript.hidden = composer.hidden = chatTitle.hidden = open;
    entry.setAttribute("aria-expanded", String(open));
  }

  entry.addEventListener("click", () => {
    toggleMenu(false);
    show(true);
    get("learning-title").focus();
    void refresh();
  });
  get("manage-learning").addEventListener("click", () => {
    dialog.showModal();
    dialogBody.focus({ preventScroll: true });
    dialogBody.scrollTop = 0;
    void refresh();
  });
  get("cancel-learning").addEventListener("click", () => dialog.close());
  input.addEventListener("input", () => { submit.disabled = pending || !input.value.trim(); });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const content = input.value.trim();
    if (pending || !content) return;
    pending = submit.disabled = input.readOnly = true;
    feedback.textContent = "处理中…";
    try {
      const { answer, updated } = await request(`${endpoint}/manage`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content }),
      });
      replies.append(element("p", "learning-user-message", content), element("p", "", answer));
      input.value = "";
      feedback.textContent = updated ? `已更新 ${updated} 条记录` : "";
      if (updated) await refresh();
      dialogBody.scrollTop = dialogBody.scrollHeight;
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      pending = input.readOnly = false;
      submit.disabled = !input.value.trim();
      if (dialog.open) input.focus();
    }
  });

  return { close: () => show(false) };
}
