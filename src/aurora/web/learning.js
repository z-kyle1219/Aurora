const endpoint = "api/v1/learning";
const labels = {
  goal: "学习目标", skill: "知识与技能", task: "实验与任务进度", preference: "学习偏好",
};

export function setupLearning({ request, element, toggleMenu, transcript, composer, openChat }) {
  const get = (id) => document.getElementById(id);
  const view = get("learning");
  const entry = get("open-learning");
  const dialog = get("learning-editor");
  const form = get("learning-form");
  const fields = get("learning-fields");
  const feedback = get("learning-form-status");
  const status = get("learning-status");
  const list = get("learning-records");
  const submit = form.querySelector('[type="submit"]');
  let editing;
  let refreshId = 0;

  function button(label, action) {
    const control = element("button", "", label);
    control.type = "button";
    control.addEventListener("click", action);
    return control;
  }

  function field(name, label, { type = "text", value = "", max, options, required } = {}) {
    const control = element(options ? "select" : type === "textarea" ? "textarea" : "input");
    if (options) {
      for (const choice of options) {
        const option = element("option", "", choice || "默认");
        option.value = choice;
        control.append(option);
      }
    } else if (type !== "textarea") {
      control.type = type;
    }
    control.name = name;
    control.value = value ?? "";
    if (max) control.maxLength = max;
    control.required = Boolean(required);
    const wrapper = element("label", "", label);
    wrapper.append(control);
    fields.append(wrapper);
  }

  function edit(kind, record = {}) {
    editing = { kind, id: record.id };
    feedback.textContent = "";
    get("learning-editor-title").textContent = record.id ? `编辑${labels[kind]}` : `记录${labels[kind]}`;
    fields.replaceChildren();
    if (kind === "preference") {
      field("presentation", "呈现顺序", { options: ["", "图或波形优先", "公式优先"], value: record.presentation });
      field("guidance", "答题方式", { options: ["", "先给提示", "直接讲解"], value: record.guidance });
      field("detail", "其他讲解偏好", { type: "textarea", value: record.detail, max: 500 });
    } else {
      field("title", kind === "skill" ? "知识或技能" : "标题", { value: record.title, max: 80, required: true });
      field("topic", "相关知识点", { value: record.topic, max: 80, required: true });
      const options = kind === "skill" ? ["待入门", "待复练", "练习中", "已掌握"] : ["进行中", "已完成"];
      field("status", "状态", { options, value: record.status ?? options[0] });
      field("detail", { goal: "备注", skill: "作答依据", task: "当前步骤" }[kind],
        { type: "textarea", value: record.detail, max: 500 });
      if (kind === "goal") field("due_date", "截止日期", { type: "date", value: record.due_date });
      if (kind === "task") field("next_step", "下一步", { value: record.next_step, max: 200 });
    }
    dialog.showModal();
  }

  async function refresh() {
    const id = ++refreshId;
    try {
      const { records } = await request(endpoint);
      if (id !== refreshId) return;
      list.replaceChildren();
      status.textContent = "";
      for (const [kind, label] of Object.entries(labels)) {
        const entries = records.filter((record) => record.kind === kind);
        const section = element("section", "learning-section");
        const heading = element("div", "learning-heading");
        heading.append(element("h2", "", label));
        if (kind !== "preference" || !entries.length) {
          heading.append(button(kind === "preference" ? "设置" : "新增", () => edit(kind)));
        }
        section.append(heading);
        if (!entries.length) section.append(element("p", "learning-meta", "暂无记录"));
        for (const record of entries) {
          const row = element("article", "learning-record");
          const info = element("div");
          const title = record.title || [record.presentation, record.guidance].filter(Boolean).join(" · ") || label;
          info.append(element("h3", "", title));
          const date = new Date(record.updated_at).toLocaleDateString("zh-CN");
          const meta = [record.topic, record.status, record.due_date && `截止 ${record.due_date}`, `更新于 ${date}`];
          info.append(element("p", "learning-meta", meta.filter(Boolean).join(" · ")));
          if (record.detail) info.append(element("p", "", record.detail));
          if (record.next_step) info.append(element("p", "", `下一步 · ${record.next_step}`));
          if (record.evidence) {
            const source = record.origin === "correction" ? "对话中纠正" : "从对话提取";
            info.append(element("p", "learning-meta", `${source} · 「${record.evidence}」`));
          }
          const actions = element("div", "learning-actions");
          actions.append(button("编辑", () => edit(kind, record)), button("删除", async () => {
            if (!window.confirm(`删除「${record.title || label}」？`)) return;
            try {
              await request(`${endpoint}/${encodeURIComponent(record.id)}`, { method: "DELETE" });
              await refresh();
            } catch (error) {
              status.textContent = error.message;
            }
          }));
          if (kind === "task" && record.source_session_id) {
            actions.prepend(button("打开原对话", () => {
              void openChat(record.source_session_id);
            }));
          }
          row.append(info, actions);
          section.append(row);
        }
        list.append(section);
      }
    } catch (error) {
      if (id === refreshId) status.textContent = error.message;
    }
  }

  function show(open) {
    view.hidden = !open;
    transcript.hidden = composer.hidden = open;
    entry.setAttribute("aria-expanded", String(open));
  }

  entry.addEventListener("click", () => {
    toggleMenu(false);
    show(true);
    get("learning-title").focus();
    void refresh();
  });
  get("close-learning").addEventListener("click", () => {
    show(false);
    get("question").focus();
  });
  get("cancel-learning").addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (event) => {
    if (submit.disabled) event.preventDefault();
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const { kind, id } = editing;
    const data = Object.fromEntries(new FormData(form));
    if (!data.due_date) delete data.due_date;
    submit.disabled = get("cancel-learning").disabled = true;
    try {
      await request(id ? `${endpoint}/${encodeURIComponent(id)}` : endpoint, {
        method: id ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...data, kind }),
      });
      dialog.close();
      if (!view.hidden) await refresh();
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      submit.disabled = get("cancel-learning").disabled = false;
    }
  });

  return {
    close: () => show(false),
    async capture(userTurn, reply) {
      const evidence = (userTurn.display_content ?? userTurn.content).trim().slice(0, 500);
      const swing = /运放|运算放大器|反相放大|同相放大/.test(evidence + reply.content)
        && /摆幅|削顶/.test(evidence + reply.content);
      const kind = /已(?:完成|接线|搭好|测量)|下一步|实验进度/.test(evidence) ? "task" : "skill";
      const topic = swing ? "运放输出摆幅" : "";
      let existing;
      if (topic && kind === "skill") {
        try {
          const { records } = await request(endpoint);
          existing = records.find((record) => record.kind === kind && record.topic === topic);
        } catch (error) {
          get("status").textContent = error.message;
          return;
        }
      }
      if (!dialog.open) edit(kind, { title: topic, topic, ...existing, detail: evidence });
    },
  };
}
