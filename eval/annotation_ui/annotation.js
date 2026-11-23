"use strict";

const byId = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="annotation-token"]').content;
const fields = [...document.querySelectorAll("[data-field]")];
const suiteButtons = [...document.querySelectorAll("[data-suite]")];
const states = [...document.querySelectorAll('input[name="state"]')];
const suiteNames = { original: "原题组", expanded: "扩展题组" };
const labelByField = {
  expected_state: "希望怎么回答",
  type: "希望怎么回答或题型",
  turns: "历史题面或轮次",
  "gold.locators": "正确出处（文档编号和章节）",
  "gold.legacy_chunk_ids": "旧片段编号",
  required_points: "必答点（每题 3–6 条）",
  "applicability.must_not_apply": "相似场景的适用边界",
  applicability: "适用条件",
  forbidden: "禁止建议",
  clarify: "必须问清的内容",
  insufficient: "应说明缺哪些材料",
  annotator: "标注人",
  date: "标注日期",
  dataset: "本组题目",
};
const errorMessages = {
  session: "标注页面的本机会话已失效。请重新打开入口。",
  historical_source: "读取历史评测设计失败。请核对项目仓库的评测设计文件。",
  local_file: "读取或保存本地文件失败。请检查目录权限，若文件正在打开可关闭后重试。",
  request: "页面输入无法校验。请刷新后重新填写本题。",
  output_exists: "已有同名标注文件。保存时会保留备份。",
};
const workspace = { suite: null, number: null, groups: {}, dirty: new Set(), busy: false };

function message(text, kind = "") {
  const element = byId("status");
  element.textContent = text;
  element.dataset.kind = kind;
}

function pageDate() {
  const today = new Date();
  return [today.getFullYear(), today.getMonth() + 1, today.getDate()].map((part) => String(part).padStart(2, "0")).join("-");
}

function group() {
  return workspace.groups[workspace.suite];
}

function currentCase() {
  const cases = group().draft.cases;
  cases[workspace.number] ??= {};
  return cases[workspace.number];
}

function setBusy(busy) {
  workspace.busy = busy;
  suiteButtons.forEach((button) => { button.disabled = busy; });
  for (const control of document.querySelectorAll("#editor input, #editor textarea, #editor button, #case-list button")) {
    control.disabled = busy;
  }
  byId("save-draft").disabled = busy || !group();
  byId("export").disabled = busy || !group();
}

async function request(path, data) {
  const options = { headers: { "X-Annotation-Token": token } };
  if (data !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) {
    throw payload;
  }
  return payload;
}

function showError(error) {
  const text = errorMessages[error?.detail] || "本地标注工具暂时无法响应。请确认运行窗口还开着。";
  message(text, "error");
}

function updateProgress() {
  const active = group();
  const entered = active.ids.filter((number) => active.draft.cases[number]?.points?.trim()).length;
  byId("progress").textContent = entered + " / " + active.ids.length + " 已写";
  for (const button of byId("case-list").children) {
    button.setAttribute("aria-current", String(button.dataset.number === workspace.number));
  }
}

function showStateOptions(value) {
  byId("known-field").hidden = value !== "clarify";
  byId("missing-field").hidden = value !== "insufficient";
  byId("points-label").textContent = value === "clarify" ? "必须问清的要点" : "回答里必须说清的要点";
}

function showSources(draft) {
  const list = byId("sources");
  const entries = draft.sources?.length ? draft.sources : [{ doc: "", heading: "" }];
  list.replaceChildren();
  for (const [index, source] of entries.entries()) {
    const row = document.createElement("div");
    row.className = "source-row";
    for (const [key, label] of [["doc", "文档编号"], ["heading", "章节标题"]]) {
      const field = document.createElement("label");
      field.className = "field";
      const name = document.createElement("span");
      name.textContent = label;
      const input = document.createElement("input");
      input.type = "text";
      input.autocomplete = "off";
      input.value = source[key];
      input.addEventListener("input", () => {
        source[key] = input.value;
        currentCase().sources = entries;
        workspace.dirty.add(workspace.suite);
      });
      field.append(name, input);
      row.append(field);
    }
    if (entries.length > 1) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "secondary";
      remove.textContent = "移除";
      remove.addEventListener("click", () => {
        entries.splice(index, 1);
        currentCase().sources = entries;
        workspace.dirty.add(workspace.suite);
        showSources(currentCase());
      });
      row.append(remove);
    }
    list.append(row);
  }
}

function showCase(number) {
  workspace.number = number;
  const active = group();
  const draft = active.draft.cases[number] || {};
  const reference = active.reference[number];
  byId("case-label").textContent = "第 " + number + " 题";
  byId("question").textContent = reference.question;
  const details = byId("reference-details");
  details.replaceChildren();
  for (const [key, label] of Object.entries({ state: "历史状态", evidence: "历史证据", guidance: "判分要点" })) {
    if (reference[key]) {
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = label;
      description.textContent = reference[key];
      details.append(term, description);
    }
  }
  for (const input of fields) {
    if (input.type === "checkbox") {
      input.checked = Boolean(draft[input.dataset.field]);
    } else {
      input.value = draft[input.dataset.field] || "";
    }
  }
  states.forEach((input) => { input.checked = input.value === draft.state; });
  showStateOptions(draft.state);
  showSources(draft);
  updateProgress();
}

async function switchSuite(suite) {
  if (workspace.busy || workspace.suite === suite) return;
  setBusy(true);
  try {
    const priorAuthor = group()?.draft.annotator || "";
    if (!workspace.groups[suite]) {
      const data = await request("/api/" + suite);
      data.draft.date ||= pageDate();
      data.draft.annotator ||= priorAuthor;
      workspace.groups[suite] = data;
    }
    workspace.suite = suite;
    const active = group();
    suiteButtons.forEach((button) => { button.setAttribute("aria-current", String(button.dataset.suite === suite)); });
    byId("suite-label").textContent = suiteNames[suite];
    byId("annotator").value = active.draft.annotator;
    byId("date").value = active.draft.date;
    byId("output-directory").textContent = "保存位置 " + active.directory;
    byId("bulk-text").value = "";
    byId("issues").hidden = true;
    const list = byId("case-list");
    list.replaceChildren();
    for (const number of active.ids) {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.number = number;
      button.textContent = number;
      button.setAttribute("aria-label", "第 " + number + " 题");
      button.addEventListener("click", () => showCase(number));
      list.append(button);
    }
    byId("editor").hidden = false;
    showCase(active.ids[0]);
    message("参考原题和历史判分要求，写下你希望新人得到的答复。");
  } catch (error) {
    showError(error);
  } finally {
    setBusy(false);
  }
}

function fieldLabel(field) {
  if (/^required_points\.\d+\.kind$/.test(field)) return "关键词要点的用途（用核对、适用、判断、交接或追问开头）";
  if (/^required_points\.\d+\.all_of/.test(field)) return "关键词组（每组至少有一个词，最多三组）";
  const specific = Object.keys(labelByField).find((key) => key === field || field.startsWith(key + "."));
  return specific ? labelByField[specific] : field;
}

function showIssues(issues) {
  const list = byId("issue-list");
  list.replaceChildren();
  const displayed = new Set();
  for (const [number, field] of issues) {
    const label = fieldLabel(field);
    const text = number === "-" ? label : "第 " + number + " 题 · " + label;
    if (displayed.has(text)) continue;
    displayed.add(text);
    const item = document.createElement("li");
    const link = document.createElement("button");
    link.type = "button";
    link.textContent = text;
    link.addEventListener("click", () => {
      if (group().ids.includes(number)) {
        showCase(number);
        byId("case-label").scrollIntoView({ behavior: "smooth", block: "start" });
      }
      if (field === "annotator" || field === "date") byId(field).focus();
    });
    item.append(link);
    list.append(item);
  }
  byId("issues").hidden = issues.length === 0;
  if (issues.length) {
    message("还有字段需要确认。点击下方的题号返回对应问题。", "error");
    byId("issues").scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

async function saveDraft() {
  await request("/api/" + workspace.suite + "/draft", group().draft);
  workspace.dirty.delete(workspace.suite);
}

async function save() {
  setBusy(true);
  try {
    await saveDraft();
    message("草稿已保存在你的电脑上。", "success");
  } catch (error) {
    showError(error);
  } finally {
    setBusy(false);
  }
}

async function generate() {
  setBusy(true);
  try {
    const endpoint = "/api/" + workspace.suite;
    const current = group();
    const checked = await request(endpoint + "/validate", current.draft);
    showIssues(checked.issues);
    if (checked.issues.length) return;

    if (current.exists && !window.confirm("本组已有评测文件。保留旧文件的备份，并用当前标注保存这一组吗？")) {
      message("已完成校验，你可以继续查看草稿。");
      return;
    }
    await saveDraft();
    const result = await request(endpoint + "/export" + (current.exists ? "?replace=true" : ""), current.draft);
    current.exists = true;
    message("已生成 " + result.path + (result.backup ? "。旧文件已备份。" : "。"), "success");
  } catch (error) {
    if (error?.issues) {
      showIssues(error.issues);
    } else {
      if (error?.detail === "output_exists") group().exists = true;
      showError(error);
    }
  } finally {
    setBusy(false);
  }
}

function pastePoints() {
  const active = group();
  const parts = new Map();
  let number = null;
  for (const line of byId("bulk-text").value.split(/\r?\n/)) {
    const header = line.match(/^\s*第\s*(\d+)\s*题\s*(?:[：:]\s*(.*))?$/);
    if (header) {
      if (!active.ids.includes(header[1]) || parts.has(header[1])) {
        message("粘贴内容有重复题号或超出本组范围。请按本组题号检查后重试。", "error");
        return;
      }
      number = header[1];
      parts.set(number, header[2] ? [header[2]] : []);
    } else if (number) {
      parts.get(number).push(line);
    } else if (line.trim()) {
      message("请先写单独一行题号，再粘贴这一题的必答点。", "error");
      return;
    }
  }
  let imported = 0;
  for (const [id, lines] of parts) {
    const draft = active.draft.cases[id] ??= {};
    const text = lines.join("\n").trim();
    if (text && !draft.points?.trim()) {
      draft.points = text;
      imported += 1;
    }
  }
  if (!imported) {
    message("本组没有可填入的空白题目。已有内容已保留。");
    return;
  }
  workspace.dirty.add(workspace.suite);
  showCase(workspace.number);
  message("已填入 " + imported + " 道空白题目的要点。请按题号确认答法和出处。", "success");
}

for (const button of suiteButtons) button.addEventListener("click", () => switchSuite(button.dataset.suite));
for (const input of fields) {
  input.addEventListener("input", () => {
    currentCase()[input.dataset.field] = input.type === "checkbox" ? input.checked : input.value;
    workspace.dirty.add(workspace.suite);
    updateProgress();
  });
}
for (const input of states) {
  input.addEventListener("change", () => {
    currentCase().state = input.value;
    workspace.dirty.add(workspace.suite);
    showStateOptions(input.value);
  });
}
for (const key of ["annotator", "date"]) {
  byId(key).addEventListener("input", (event) => {
    group().draft[key] = event.target.value;
    workspace.dirty.add(workspace.suite);
  });
}
byId("save-draft").addEventListener("click", save);
byId("export").addEventListener("click", generate);
byId("import-points").addEventListener("click", pastePoints);
byId("add-source").addEventListener("click", () => {
  const draft = currentCase();
  const sources = draft.sources?.length ? draft.sources : [{ doc: "", heading: "" }];
  draft.sources = [...sources, { doc: "", heading: "" }];
  workspace.dirty.add(workspace.suite);
  showSources(draft);
  byId("sources").lastElementChild.querySelector("input").focus();
});
window.addEventListener("beforeunload", (event) => {
  if (workspace.dirty.size) {
    event.preventDefault();
    event.returnValue = "";
  }
});
switchSuite("original");
