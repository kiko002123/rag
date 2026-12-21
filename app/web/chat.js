"use strict";

const thread = document.querySelector("#thread");
const composer = document.querySelector("#composer");
const input = document.querySelector("#question");
const send = document.querySelector("#send");
const empty = document.querySelector("#empty");
const requestStatus = document.querySelector("#request-status");
const dialog = document.querySelector("#source-dialog");
const sourceContent = document.querySelector("#source-content");

const statusLabels = {
  answered: "核对建议",
  clarify: "需要补充信息",
  insufficient_evidence: "依据不足",
};

let history = [];
let previous = null;
// Presentation history stays in this tab. Showing a step does not mean the user completed it.
const presented = new Set();
let selectedSource = null;
let currentTurn = null;
let activeRequest = null;
let sourceRequest = null;

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, action) {
  const node = element("button", label);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

async function request(path, options = {}) {
  const response = await fetch(path, options);
  if (response.status === 204) return null;
  const result = await response.json();
  if (!response.ok) throw result.detail;
  return result;
}

function post(path, data, signal) {
  return request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
    signal,
  });
}

function updateControls() {
  send.disabled = activeRequest !== null;
  document.querySelector("#stop").hidden = !activeRequest;
  for (const control of thread.querySelectorAll("[data-continue]")) {
    control.disabled = send.disabled || control.closest(".turn") !== currentTurn?.node;
  }
}

function currentPayload() {
  const question = history.at(-1);
  const prior = history.slice(0, -1);
  const context = prior.length > 5 ? [prior[0], ...prior.slice(-4)] : prior;
  return { question, context, selected_source_id: selectedSource, previous };
}

function startTurn(label) {
  empty.hidden = true;
  const node = element("article", "", "turn");
  const response = element("div", "", "response");
  node.append(element("p", label, "prompt"), response);
  thread.append(node);
  const turn = { node, response, payload: currentPayload() };
  currentTurn = turn;
  return turn;
}

async function previewSource(id) {
  sourceRequest?.abort();
  const controller = new AbortController();
  sourceRequest = controller;
  sourceContent.replaceChildren(element("p", "正在读取出处…", "muted"));
  dialog.showModal();
  try {
    const source = await request("/sources/" + encodeURIComponent(id), { signal: controller.signal });
    if (controller.signal.aborted) return;
    sourceContent.replaceChildren(
      element("h3", source.title),
      element("p", [source.case_id, source.section].join(" · ")),
      element("p", source.source_file + " · " + (/\.pdf$/i.test(source.source_file) ? "页 " : /\.(md|txt)$/i.test(source.source_file) ? "行 " : "正文块 ") + source.block_start + "–" + source.block_end, "muted"),
      element("p", source.text, "source-text"),
    );
  } catch (error) {
    if (!controller.signal.aborted) {
      sourceContent.replaceChildren(element("p", typeof error === "string" ? error : "出处暂时无法读取。"));
    }
  }
}

function relatedCases(turn, candidates) {
  const details = element("details", "", "related");
  details.append(element("summary", "查看相关案例（" + candidates.length + "）"));
  const list = element("div", "", "related-list");
  for (const candidate of candidates) {
    const card = element("article", "", "case");
    const excerpt = candidate.text.trim();
    card.append(
      element("h3", candidate.title),
      element("p", [candidate.case_id, candidate.section].join(" · "), "muted"),
      element("p", excerpt.length > 160 ? excerpt.slice(0, 160) + "…" : excerpt),
    );
    const actions = element("div", "", "actions");
    const proceed = button("按此情况继续", () => {
      if (activeRequest || turn !== currentTurn) return;
      selectedSource = candidate.chunk_id;
      void loadAnswer(startTurn("按此情况继续 · " + candidate.title + " · " + candidate.section));
    });
    proceed.dataset.continue = "";
    actions.append(button("查看出处", () => previewSource(candidate.chunk_id)), proceed);
    card.append(actions);
    list.append(card);
  }
  details.append(list);
  return details;
}

function feedback(answerId) {
  const group = element("div", "", "feedback");
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "反馈");
  const status = element("span", "", "muted");
  status.setAttribute("role", "status");
  const options = [["有用", "helpful"], ["不适用", "not_applicable"], ["步骤不完整", "incomplete"]];
  const controls = options.map(([label, rating]) => {
    const control = button(label, async () => {
      for (const item of controls) item.disabled = true;
      status.textContent = "正在保存反馈…";
      try {
        await post("/feedback/" + encodeURIComponent(answerId), { rating });
        for (const item of controls) item.setAttribute("aria-pressed", String(item === control));
        status.textContent = "已记录反馈";
      } catch {
        status.textContent = "反馈保存失败，请重试。";
      } finally {
        for (const item of controls) item.disabled = false;
      }
    });
    control.setAttribute("aria-pressed", "false");
    return control;
  });
  group.append(...controls, status);
  return group;
}

function renderAnswer(turn, answer) {
  if (turn.payload.selected_source_id && answer.candidates[0]?.chunk_id !== turn.payload.selected_source_id) {
    selectedSource = null;
  }
  const candidates = new Map(answer.candidates.map((item) => [item.chunk_id, item]));
  const fresh = answer.checks.filter(check => {
    const action = check.action.normalize("NFKC").replace(/\s+/g, "")
      .replace(/^(?:请|再|先|继续)*(?:查看|检查|核对|比对)(?:一下)?/, "").replace(/[。.!！]+$/, "");
    const cases = new Set(check.source_ids.map(id => candidates.get(id)?.case_id || id));
    const key = JSON.stringify([[...cases].sort(), action]);
    if (presented.has(key)) return false;
    presented.add(key);
    return true;
  });
  previous = {
    answer_id: answer.answer_id,
    questions: answer.status === "clarify" ? answer.missing_information.slice(0, 2) : [],
    options: answer.options || [],
    given: answer.checks.map(check => check.action).filter(text => text.length <= 1000).slice(0, 6)
  };
  const repeated = answer.checks.length && !fresh.length;
  const response = turn.response;
  response.replaceChildren(
    element("p", statusLabels[answer.status], "reply-status"),
    element("p", repeated && !answer.message.includes("需有权限人员")
      ? "这些步骤上面已列过。请补充核对结果，我再帮你找下一步。" : answer.message),
  );
  response.dataset.status = answer.status;
  if (fresh.length) {
    const list = element("ol");
    for (const check of fresh) {
      const item = element("li", check.action);
      const citations = element("div", "", "actions");
      for (const id of new Set(check.source_ids)) {
        const reference = candidates.get(id);
        const label = reference ? "查看出处 · " + reference.title + " · " + reference.section : "查看出处";
        citations.append(button(label, () => previewSource(id)));
      }
      item.append(citations);
      list.append(item);
    }
    response.append(list);
  }
  if (answer.missing_information.length) {
    const gap = element("div", "", "gap");
    gap.append(element("h3", answer.status === "clarify" ? "请确认" : "还需要的依据"));
    const list = element("ul");
    for (const item of answer.missing_information) list.append(element("li", item));
    gap.append(list);
    if (answer.status === "clarify") {
      const choices = element("div", "", "actions");
      for (const label of [...(answer.options || []), "先按最常见情况给我"]) {
        const choose = button(label, () => {
          if (turn !== currentTurn || activeRequest) return;
          input.value = label;
          composer.requestSubmit();
        });
        choose.dataset.continue = "";
        choices.append(choose);
      }
      gap.append(choices);
    }
    response.append(gap);
  }
  if (answer.candidates.length) response.append(relatedCases(turn, answer.candidates));
  if (answer.status !== "clarify") response.append(feedback(answer.answer_id));
}

async function loadAnswer(turn) {
  const controller = new AbortController();
  activeRequest = controller;
  delete turn.response.dataset.status;
  turn.response.replaceChildren(element("p", "正在查找案例并生成答复…", "muted"));
  requestStatus.textContent = "正在处理";
  updateControls();
  try {
    const answer = await post("/dialogue/ask", turn.payload, controller.signal);
    if (!controller.signal.aborted) renderAnswer(turn, answer);
  } catch (error) {
    if (controller.signal.aborted) return;
    const message = typeof error === "string" ? error : error instanceof Error ? null : error?.message;
    turn.response.dataset.status = "error";
    turn.response.replaceChildren(
      element("p", message || "请求暂时失败，请重试。"),
      button("重试", () => {
        if (!activeRequest && currentTurn === turn) void loadAnswer(turn);
      }),
    );
    if (error?.candidates?.length) turn.response.append(relatedCases(turn, error.candidates));
  } finally {
    if (activeRequest === controller) {
      activeRequest = null;
      requestStatus.textContent = "";
      updateControls();
    }
  }
}

document.querySelector("#stop").addEventListener("click", () => {
  if (!activeRequest || !currentTurn) return;
  activeRequest.abort();
  activeRequest = null;
  const turn = currentTurn;
  if (!turn.payload.selected_source_id || turn.submitted) history.pop();
  if (!input.value) input.value = turn.submitted || turn.payload.question;
  turn.response.replaceChildren(element("p", "已停止等待，可以编辑后重发。"));
  requestStatus.textContent = "";
  updateControls();
  input.focus();
});

document.querySelector("#example").addEventListener("click", (event) => {
  input.value = event.currentTarget.textContent;
  input.focus();
});

composer.addEventListener("submit", (event) => {
  event.preventDefault();
  const question = input.value.trim();
  if (!question || activeRequest) return;
  const ordinal = question.match(/^(?:选|是)?第?([一二三四五1-5])(?:个|种|项|条)?[。！]?$/);
  const selected = ordinal && previous?.options["一二三四五12345".indexOf(ordinal[1]) % 5];
  history.push(selected || question);
  input.value = "";
  const turn = startTurn(question);
  turn.submitted = question;
  void loadAnswer(turn);
  input.focus();
});

input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    composer.requestSubmit();
  }
});

document.querySelector("#reset").addEventListener("click", () => {
  activeRequest?.abort();
  sourceRequest?.abort();
  if (dialog.open) dialog.close();
  activeRequest = null;
  currentTurn = null;
  history = [];
  previous = null;
  presented.clear();
  selectedSource = null;
  thread.replaceChildren();
  empty.hidden = false;
  input.value = "";
  requestStatus.textContent = "";
  updateControls();
  input.focus();
});

dialog.addEventListener("close", () => sourceRequest?.abort());
