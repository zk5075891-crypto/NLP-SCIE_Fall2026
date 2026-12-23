// 前端逻辑：词本切换 + 答题闭环 + 词本导入 + 每日任务量。
// 判分全部在后端（/api/answer），答案不下发到前端。
"use strict";

const $ = (id) => document.getElementById(id);

const VIEWS = ["books", "today", "words", "stats", "dict", "ai", "settings", "import"];
const BOOK_KEY = "lw_current_book";
const state = { current: null, right: 0, wrong: 0, locked: false, book: "", skippedIds: [], dash: null, order: "", pendingForce: false };

function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// 只取主要那一条词性，压成一行，用于标题或列表末尾
function oneLineMeaning(m, maxLen) {
  const rows = posRows(m);
  if (!rows.length) return "";
  const first = rows[0];
  const text = (first.pos ? first.pos + " " : "") + first.def.replace(/[；;]/g, "，");
  const limit = maxLen || 30;
  return text.length > limit ? text.slice(0, limit) + "…" : text;
}

function fmtMeaning(m) {
  return oneLineMeaning(m, 30);
}

// 义项太多时只列前几个，避免一行刷屏
function briefSenses(list, limit) {
  const arr = list || [];
  const n = limit || 4;
  if (arr.length <= n) return arr.join("、");
  return arr.slice(0, n).join("、") + ` …等 ${arr.length} 个义项`;
}

// 把 "adj. 抽象的；深奥的\nn. 摘要；抽象概念" 解析成 [{pos, def}]
function posRows(meaning) {
  const rows = [];
  String(meaning || "")
    .split("\n")
    .forEach((line) => {
      const s = line.trim();
      if (!s) return;
      const m = s.match(/^([a-zA-Z]{1,6}\.)\s*(.*)$/);
      if (m) {
        rows.push({ pos: m[1], def: m[2] });
      } else if (rows.length) {
        rows[rows.length - 1].def += "，" + s;
      } else {
        rows.push({ pos: "", def: s });
      }
    });
  return rows;
}

// 释义按词性分行：左边词性，右边这个词性下的所有意思
function senseHtml(meaning, limit) {
  const rows = posRows(meaning);
  if (!rows.length) return "";
  const n = limit || rows.length;
  const shown = rows
    .slice(0, n)
    .map((r) => {
      const def = escapeHtml(r.def.replace(/[；;]/g, "，"));
      const pos = r.pos ? `<span class="sense-pos">${escapeHtml(r.pos)}</span>` : "";
      return `<div class="sense-row">${pos}<span class="sense-def">${def}</span></div>`;
    })
    .join("");
  const more =
    rows.length > n
      ? `<div class="sense-more">另外还有 ${rows.length - n} 个词性</div>`
      : "";
  return `<div class="sense-list">${shown}${more}</div>`;
}

function bookQuery() {
  return state.book ? "?book=" + encodeURIComponent(state.book) : "";
}

/* ================= 词本 ================= */

async function loadBooks(prefer) {
  try {
    const res = await fetch("/api/books");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const list = await res.json();
    const sel = $("book-select");
    const want = prefer || localStorage.getItem(BOOK_KEY) || "";

    if (!list.length) {
      sel.innerHTML = '<option value="">（还没有词本）</option>';
      state.book = "";
      $("book-meta").textContent = "先去「导入词本」加一批单词";
      return;
    }

    sel.innerHTML = list
      .map((b) => `<option value="${escapeHtml(b.book)}">${escapeHtml(b.book)}（${b.total} 词）</option>`)
      .join("");

    const exists = list.some((b) => b.book === want);
    state.book = exists ? want : list[0].book;
    sel.value = state.book;
    localStorage.setItem(BOOK_KEY, state.book);
    renderBookMeta(list);
  } catch (err) {
    console.error("加载词本失败", err);
  }
}

function renderBookMeta(list) {
  const cur = (list || []).find((b) => b.book === state.book);
  if (!cur) {
    $("book-meta").textContent = "";
    return;
  }
  $("book-meta").textContent =
    `${cur.total} 词，已练 ${cur.learned}，已掌握 ${cur.mastered}`;
}

$("book-select").addEventListener("change", async (e) => {
  state.book = e.target.value;
  state.skippedIds = [];
  localStorage.setItem(BOOK_KEY, state.book);
  const res = await fetch("/api/books");
  renderBookMeta(res.ok ? await res.json() : []);
  const active = document.querySelector(".nav-item.active");
  showView(active ? active.dataset.view : "today");
});

/* ================= 视图切换 ================= */

function showView(name) {
  VIEWS.forEach((v) => {
    const el = $("view-" + v);
    if (el) el.hidden = v !== name;
  });
  document.querySelectorAll(".nav-item").forEach((n) => {
    n.classList.toggle("active", n.dataset.view === name);
  });
  if (location.hash !== "#" + name) {
    history.replaceState(null, "", "#" + name);
  }

  if (name === "books") {
    loadBookCards();
  } else if (name === "today") {
    loadDashboard();
    loadQuestion();
  } else if (name === "words") {
    loadWords();
  } else if (name === "stats") {
    loadStats();
    loadMemory();
  } else if (name === "settings") {
    loadSettings();
    loadSynonyms();
  }
}

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", (e) => {
    e.preventDefault();
    showView(item.dataset.view);
  });
});

/* ================= 今日任务数字 ================= */

function renderProgress(kind, done, goal) {
  const text = $("prog-" + kind + "-text");
  const bar = $("prog-" + kind + "-bar");
  if (!text || !bar) return;
  if (!goal || goal <= 0) {
    // 第一天没有学过的词，分母就是 0，不写「未设上限」
    text.textContent = done + " / 0";
    bar.style.width = "0%";
    bar.classList.remove("full");
    return;
  }
  text.textContent = done + " / " + goal;
  const pct = Math.min(100, (done / goal) * 100);
  bar.style.width = pct + "%";
  bar.classList.toggle("full", done >= goal);
}

async function loadDashboard() {
  try {
    const res = await fetch("/api/dashboard" + bookQuery(), { cache: "no-store" });
    if (!res.ok) throw new Error("HTTP " + res.status);
    const d = await res.json();
    state.dash = d;
    $("stat-due").textContent = d.due;
    $("stat-new").textContent = d.new;
    $("stat-total").textContent = d.total;
    $("stat-done").textContent = d.today_done;
    if ($("brand-days")) $("brand-days").textContent = d.study_days || 0;
    if ($("brand-group")) $("brand-group").textContent = d.today_group || 1;

    // 今天答对 / 答错以库里的记录为准，刷新页面不会重新从 0 数
    if (typeof d.today_right === "number") {
      state.right = d.today_right;
      state.wrong = d.today_wrong || 0;
      renderScore();
    }

    // 顶部两条进度：今天该做的量做到哪了
    renderProgress("review", d.done_review, d.goal_review);
    renderProgress("new", d.done_new, d.goal_new);
  } catch (err) {
    console.error("加载今日任务失败", err);
  }
}

/* ================= 答题 ================= */

function renderScore() {
  $("quiz-score").textContent = `答对 ${state.right}　答错 ${state.wrong}`;
}

function resetFeedback() {
  const fb = $("quiz-feedback");
  fb.textContent = "";
  fb.className = "quiz-feedback";
}

/* AI 讲讲：事实部分本地直接给，模型只补四件它才会的事 */
const TUTOR_FIELDS = [
  ["容易漏", "miss"],
  ["例句", "example"],
  ["词根", "root"],
  ["辨析", "confuse"],
  ["备注", "note"],
];

function resetTutor() {
  const btn = $("quiz-explain");
  if (btn) {
    btn.hidden = true;
    btn.disabled = false;
    btn.textContent = "AI 讲讲这个词";
  }
  const drillBtn = $("quiz-drill");
  if (drillBtn) {
    drillBtn.hidden = true;
    drillBtn.disabled = false;
    drillBtn.textContent = "用它造句";
  }
  const qBtn = $("quiz-question");
  if (qBtn) {
    qBtn.hidden = true;
    qBtn.disabled = false;
    qBtn.textContent = "AI 出四选一";
  }
  const box = $("quiz-tutor");
  if (box) {
    box.hidden = true;
    box.innerHTML = "";
  }
  const drillBox = $("quiz-drill-box");
  if (drillBox) {
    drillBox.hidden = true;
    drillBox.innerHTML = "";
  }
  const qBox = $("quiz-question-box");
  if (qBox) {
    qBox.hidden = true;
    qBox.innerHTML = "";
  }
  state.drillTask = "";
}

// 模型按「词根：xxx」的格式回，这里切成一条一条，认不出就整段照显
function parseLines(text, fields) {
  const out = [];
  let next = 0;
  String(text || "").split("\n").forEach((raw) => {
    const line = raw.replace(/[*#>`]/g, "").trim();
    if (!line) return;
    let hit = "";
    for (const cn of fields) {
      if (line.startsWith(cn)) {
        hit = cn;
        break;
      }
    }
    if (hit) {
      const val = line.slice(hit.length).replace(/^[：:，,、\s]+/, "").trim();
      if (val && val !== "跳过" && val !== "跳过。") out.push({ tag: hit, val });
      next = fields.indexOf(hit) + 1;
      return;
    }
    // 模型偶尔漏写行首标签，按顺序认领，别整段糊成一块
    if (next < fields.length) {
      out.push({ tag: fields[next], val: line });
      next += 1;
    } else {
      out.push({ tag: "", val: line });
    }
  });
  return out;
}

function parseTutor(text) {
  return parseLines(text, TUTOR_FIELDS.map(([cn]) => cn));
}

function renderFacts(f) {
  if (!f) return "";
  const rows = [];
  if (f.meaning) rows.push(["释义", f.meaning.replace(/\n/g, "　")]);
  const acc = [];
  if (f.right || f.wrong) acc.push(`答对 ${f.right} 次`, `答错 ${f.wrong} 次`);
  if (f.interval) acc.push(`间隔 ${f.interval} 天`);
  if (acc.length) rows.push(["记录", acc.join("　")]);
  if (f.last_answer) rows.push(["上次写的", f.last_answer]);
  if (f.next_review) rows.push(["下次复习", f.next_review]);
  if (f.lookalike && f.lookalike.length) rows.push(["易混", f.lookalike.join("、")]);
  return rows
    .map(
      ([k, v]) =>
        `<div class="tutor-fact"><span class="tutor-fact-k">${escapeHtml(k)}</span>` +
        `<span class="tutor-fact-v">${escapeHtml(v)}</span></div>`
    )
    .join("");
}

async function showTutor() {
  if (!state.current) return;
  const btn = $("quiz-explain");
  const box = $("quiz-tutor");
  btn.disabled = true;
  btn.textContent = "正在组织语言";
  box.hidden = false;
  box.innerHTML = '<p class="tutor-wait">按这个词的记录在写，几秒就好</p>';
  try {
    const res = await fetch("/api/explain", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.current.id }),
    });
    const d = await res.json();
    if (d.error) throw new Error(d.error);
    const items = parseTutor(d.text);
    const tag = d.source === "llm" ? "大模型" : "本地规则";
    const body = items
      .map(
        (it) =>
          `<p class="tutor-line">${
            it.tag ? `<span class="tutor-tag">${escapeHtml(it.tag)}</span>` : ""
          }${escapeHtml(it.val)}</p>`
      )
      .join("");
    box.innerHTML =
      `<div class="tutor-head">${tag} · ${escapeHtml(d.model || "")}</div>` +
      `<div class="tutor-facts">${renderFacts(d.facts)}</div>` +
      `<div class="tutor-body">${body}</div>` +
      `<details class="tutor-prompt"><summary>看看喂给模型的记忆</summary>` +
      `<pre>${escapeHtml(d.prompt || "")}</pre></details>`;
    btn.hidden = true;
  } catch (err) {
    box.innerHTML = `<p class="tutor-wait">没讲成：${escapeHtml(String(err.message || err))}</p>`;
    btn.textContent = "再试一次";
  } finally {
    btn.disabled = false;
  }
}

/* 造句练习：模型出一道中文题，你翻成英文，模型再批 */
async function showDrill() {
  if (!state.current) return;
  const btn = $("quiz-drill");
  const box = $("quiz-drill-box");
  btn.disabled = true;
  btn.textContent = "在出题";
  box.hidden = false;
  box.innerHTML = '<p class="tutor-wait">正在挑一个句子</p>';
  try {
    const res = await fetch("/api/drill", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: state.current.id }),
    });
    const d = await res.json();
    if (d.error) throw new Error(d.error);
    const items = parseLines(d.text, ["任务", "提示"]);
    const task = (items.find((i) => i.tag === "任务") || {}).val || d.text;
    const hint = (items.find((i) => i.tag === "提示") || {}).val || "";
    state.drillTask = task;
    const tag = d.source === "llm" ? "造句练习" : "造句练习";
    box.innerHTML =
      `<div class="tutor-head">${tag} · ${escapeHtml(d.model || "")}</div>` +
      `<p class="drill-task">${escapeHtml(task)}</p>` +
      (hint ? `<p class="drill-hint">${escapeHtml(hint)}</p>` : "") +
      '<textarea id="drill-input" rows="2" placeholder="写一句英文，写完交上来"></textarea>' +
      '<div class="quiz-actions"><button class="btn btn-primary" id="drill-submit" type="button">交作业</button></div>' +
      '<div class="drill-result"></div>';
    $("drill-input").focus();
    $("drill-submit").addEventListener("click", submitDrill);
    btn.hidden = true;
  } catch (err) {
    box.innerHTML = `<p class="tutor-wait">出不了题：${escapeHtml(String(err.message || err))}</p>`;
    btn.textContent = "再试一次";
  } finally {
    btn.disabled = false;
    if (!btn.hidden) btn.textContent = btn.textContent || "用它造句";
  }
}

async function submitDrill() {
  const input = $("drill-input");
  const out = document.querySelector("#quiz-drill-box .drill-result");
  const btn = $("drill-submit");
  const sentence = (input.value || "").trim();
  if (!sentence) {
    out.innerHTML = '<p class="tutor-wait">先写一句英文</p>';
    input.focus();
    return;
  }
  btn.disabled = true;
  btn.textContent = "在批";
  out.innerHTML = '<p class="tutor-wait">正在看你的句子</p>';
  try {
    const res = await fetch("/api/drill/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.current.id,
        task: state.drillTask || "",
        sentence: sentence,
      }),
    });
    const d = await res.json();
    if (d.error) throw new Error(d.error);
    const items = parseLines(d.text, ["义项", "时态", "冠词与单复数", "介词与搭配", "更好", "鼓励"]);
    out.innerHTML = items
      .map(
        (it) =>
          `<p class="tutor-line">${
            it.tag ? `<span class="tutor-tag">${escapeHtml(it.tag)}</span>` : ""
          }${escapeHtml(it.val)}</p>`
      )
      .join("");
    btn.hidden = true;
    input.disabled = true;
  } catch (err) {
    out.innerHTML = `<p class="tutor-wait">批不了：${escapeHtml(String(err.message || err))}</p>`;
    btn.disabled = false;
    btn.textContent = "再交一次";
  }
}

/* ================= AI 出四选一 ================= */

async function showQuestion() {
  if (!state.current) return;
  const btn = $("quiz-question");
  const box = $("quiz-question-box");
  btn.disabled = true;
  btn.textContent = "在出题";
  box.hidden = false;
  box.innerHTML = '<p class="tutor-wait">正在出四选一…</p>';
  try {
    const res = await fetch("/api/question", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ word: state.current.word }),
    });
    const d = await res.json();
    if (d.error) throw new Error(d.error);
    const tag = d.source === "llm" ? "大模型出题" : "本地出题";
    const opts = (d.options || [])
      .map((o, i) => `<button class="quiz-option" data-i="${i}">${escapeHtml(o)}</button>`)
      .join("");
    box.innerHTML =
      `<div class="tutor-head">${tag}</div>` +
      `<p class="drill-task">${escapeHtml(d.question || "")}</p>` +
      `<div class="quiz-options">${opts}</div>` +
      `<p class="quiz-option-note" hidden></p>`;
    box.querySelectorAll(".quiz-option").forEach((el) => {
      el.addEventListener("click", () => {
        const i = parseInt(el.dataset.i, 10);
        const correct = d.options[i] === d.answer;
        box.querySelectorAll(".quiz-option").forEach((o, j) => {
          if (j === i) o.classList.add(correct ? "correct" : "wrong");
          else if (d.options[j] === d.answer) o.classList.add("correct");
          o.disabled = true;
        });
        const note = box.querySelector(".quiz-option-note");
        note.hidden = false;
        note.textContent =
          (correct ? "答对了" : "答案是") + `：${d.answer}` +
          (d.hint ? `（${d.hint}）` : "");
      });
    });
    btn.hidden = true;
  } catch (err) {
    box.innerHTML = `<p class="tutor-wait">出不了题：${escapeHtml(String(err.message || err))}</p>`;
    btn.textContent = "再试一次";
  } finally {
    btn.disabled = false;
  }
}

/* ================= AI 助教对话 ================= */

let chatHistory = [];

function appendChat(role, text) {
  const box = $("chat-box");
  if (!box) return;
  const div = document.createElement("div");
  div.className = "chat-msg " + (role === "user" ? "chat-user" : "chat-assistant");
  const p = document.createElement("p");
  p.className = "chat-text";
  p.textContent = text;
  div.appendChild(p);
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function sendChat() {
  const input = $("chat-message");
  const btn = $("chat-send");
  const msg = (input.value || "").trim();
  if (!msg || btn.disabled) return;
  appendChat("user", msg);
  input.value = "";
  btn.disabled = true;

  const box = $("chat-box");
  const tmp = document.createElement("div");
  tmp.className = "chat-msg chat-assistant chat-tmp";
  tmp.textContent = "在想…";
  box.appendChild(tmp);
  box.scrollTop = box.scrollHeight;

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg, history: chatHistory }),
    });
    const d = await res.json();
    tmp.remove();
    const clean = d.text || "（没收到回答）";
    appendChat("assistant", clean);
    chatHistory.push({ role: "user", content: msg });
    chatHistory.push({ role: "assistant", content: clean });
    if (d.difficult_words && d.difficult_words.length) {
      appendChat("assistant", "建议复习：" + d.difficult_words.join("、"));
    }
  } catch (err) {
    tmp.remove();
    appendChat("assistant", "出错了：" + err);
  } finally {
    btn.disabled = false;
    input.focus();
  }
}

/* ================= 答完一组的鼓励反馈 ================= */

async function loadFeedback(q) {
  const el = $("quiz-feedback");
  try {
    const res = await fetch("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        total: q.done_today || 0,
        correct: q.today_right || 0,
      }),
    });
    const d = await res.json();
    if (d.text) {
      el.className = "quiz-feedback good";
      el.innerHTML =
        '<span class="fb-head">今天小结</span>' +
        `<span class="fb-body">${escapeHtml(d.text)}</span>`;
    }
  } catch (err) {
    /* 反馈失败不影响主流程 */
  }
}

async function loadQuestion() {
  state.locked = false;
  state.pendingForce = false;
  resetFeedback();
  resetTutor();

  const input = $("quiz-input");
  input.value = "";
  input.disabled = false;
  $("quiz-submit").disabled = false;
  $("quiz-next").hidden = true;
  $("quiz-reveal").hidden = true;
  $("quiz-accept").hidden = true;
  $("quiz-extra").hidden = true;

  try {
    const ex = state.skippedIds.length ? "&exclude=" + state.skippedIds.join(",") : "";
    const res = await fetch("/api/session" + bookQuery() + ex, { cache: "no-store" });
    if (!res.ok) throw new Error("HTTP " + res.status);
    const q = await res.json();

    if (q.finished) {
      state.current = null;
      // 「做完了」只留给真的全过了的那天，有一个没记住就直说
      const missed =
        Math.max(0, (q.goal_new || 0) - (q.done_new || 0)) +
        Math.max(0, (q.goal_review || 0) - (q.done_review || 0));
      if (q.reason === "quota") {
        $("quiz-word").textContent = missed > 0 ? "今天这批过完了" : "今天做完了";
        $("quiz-sub").innerHTML =
          missed > 0
            ? `<span class="tag tag-plain">还有 ${missed} 个没记住，明天接着来</span>`
            : `<span class="tag tag-plain">今天该做的都过了</span>`;
        $("quiz-extra").textContent = "再学一组";
        $("quiz-extra").hidden = false;
        loadFeedback(q);
      } else {
        $("quiz-word").textContent = "今天没有要练的词了";
        $("quiz-sub").innerHTML =
          `<span class="tag tag-plain">本词本 ${q.total} 个词，到期的都练完了</span>`;
      }
      $("quiz-progress").textContent = "";
      input.disabled = true;
      $("quiz-submit").disabled = true;
      $("quiz-skip").hidden = true;
      renderScore();
      return;
    }

    state.current = q;
    $("quiz-skip").hidden = false;
    $("quiz-word").textContent = q.word;
    $("quiz-sub").innerHTML = q.retry
      ? '<span class="tag tag-recycle">刚才答错的，再过一遍</span>'
      : q.recycle
        ? '<span class="tag tag-recycle">这一组刚练过，再过一遍</span>'
        : q.is_new
          ? '<span class="tag tag-new">新词</span>'
          : `<span class="tag tag-review">第 ${q.review_count + 1} 次复习</span>`;
    $("quiz-progress").textContent =
      q.remaining > 0 ? `后面还有 ${q.remaining} 个` : "这是最后一个了";
    input.focus();
  } catch (err) {
    $("quiz-word").textContent = "加载失败";
    $("quiz-sub").textContent = String(err);
  }
}

async function submitAnswer(skip, force, accept) {
  if (state.locked || !state.current) return;

  const input = $("quiz-input");
  const answer = skip ? "" : (accept ? state.current.input : input.value);
  if (!skip && !answer.trim()) {
    input.focus();
    return;
  }

  state.locked = true;
  input.disabled = true;
  $("quiz-submit").disabled = true;
  $("quiz-accept").hidden = true;

  try {
    const res = await fetch("/api/answer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: state.current.id,
        answer: answer,
        force: !!force,
        skip: !!skip,
        accept: !!accept,
      }),
    });
    const r = await res.json();
    const fb = $("quiz-feedback");

    if (r.error) {
      fb.textContent = r.error;
      fb.className = "quiz-feedback bad";
      state.locked = false;
      input.disabled = false;
      $("quiz-submit").disabled = false;
      return;
    }

    // 这一题答完了，可以把记忆交给模型讲一讲，也可以让它出一道造句题
    $("quiz-explain").hidden = false;
    $("quiz-drill").hidden = false;
    $("quiz-question").hidden = false;

    // 跳过：看答案，这一道算走过（进度条走一格），但不算对错
    if (r.level === "skipped") {
      if (!state.skippedIds.includes(state.current.id)) {
        state.skippedIds.push(state.current.id);
      }
      fb.className = "quiz-feedback skipped";
      fb.innerHTML =
        '<span class="fb-head">先看看答案</span>' +
        `<div class="fb-word-line">${escapeHtml(r.word)}</div>` +
        senseHtml(r.meaning, 6) +
        '<span class="fb-note">这一道算过了，明天还会再练</span>';
      $("quiz-reveal").hidden = true;
      $("quiz-next").hidden = false;
      $("quiz-next").focus();
      loadDashboard();
      return;
    }

    if (r.level === "synonym") {
      state.right += 1;
      const extra = r.notes && r.notes.length ? r.notes.join("，") : "";
      fb.className = "quiz-feedback synonym";
      fb.innerHTML =
        '<span class="fb-head">意思对了</span>' +
        `<div class="fb-word-line">${escapeHtml(r.word)}</div>` +
        senseHtml(r.meaning, 5) +
        (extra ? `<span class="fb-body">${escapeHtml(extra)}</span>` : "") +
        `<span class="fb-note">${r.interval_days} 天后再复习</span>`;
      $("quiz-reveal").hidden = true;
      $("quiz-next").hidden = false;
      $("quiz-next").focus();
      renderScore();
      loadDashboard();
      return;
    }

    if (r.level === "exact") {
      state.right += 1;
      const extras = [];
      if (r.hit.length > 1) extras.push(`这个词你答出了 ${r.hit.length} 个义项`);
      if (r.missed.length) extras.push(`它还有：${briefSenses(r.missed)}`);
      if (r.notes && r.notes.length) extras.push(r.notes.join("，"));
      fb.className = "quiz-feedback good";
      fb.innerHTML =
        '<span class="fb-head">答对了</span>' +
        `<div class="fb-word-line">${escapeHtml(r.word)}</div>` +
        senseHtml(r.meaning, 5) +
        (extras.length ? `<span class="fb-body">${escapeHtml(extras.join("\n"))}</span>` : "") +
        `<span class="fb-note">${r.interval_days} 天后再复习</span>`;
      $("quiz-reveal").hidden = true;
      $("quiz-next").hidden = false;
      $("quiz-next").focus();
      renderScore();
      loadDashboard();
      return;
    }

    if (r.level === "near") {
      const lines = [];
      if (r.best_input && r.best_sense) {
        lines.push(`你写「${r.best_input}」，这一项词典记的是「${r.best_sense}」`);
      }
      lines.push("意思接近，但没对上任何一个义项");
      fb.className = "quiz-feedback near";
      fb.innerHTML =
        '<span class="fb-head">差一点</span>' +
        `<span class="fb-body">${escapeHtml(lines.join("\n"))}</span>` +
        '<span class="fb-note">如果你觉得这个说法确实对，点「这个也算对」就会记成答对</span>';
      // 记住这次写的说法，用户点「这个也算对」时原样提交
      state.current.input = input.value;
      $("quiz-accept").hidden = false;
      $("quiz-reveal").hidden = false;
      $("quiz-next").hidden = true;
      state.locked = false;
      input.disabled = false;
      $("quiz-submit").disabled = false;
      input.select();
      return;
    }

    // 判错还没落库：先给一次「这个也算对」的机会，点「下一个」才真的记错
    if (!r.recorded) {
      const mine = r.input ? `你写的是「${r.input}」` : "这题跳过了";
      fb.className = "quiz-feedback bad";
      fb.innerHTML =
        '<span class="fb-head">还不对</span>' +
        `<div class="fb-word-line">${escapeHtml(r.word)}</div>` +
        senseHtml(r.meaning, 6) +
        `<span class="fb-note">${escapeHtml(mine)}，如果这个说法你确认对，可以改判</span>`;
      state.current.input = input.value;
      state.pendingForce = true;
      $("quiz-accept").hidden = false;
      $("quiz-reveal").hidden = true;
      $("quiz-next").hidden = false;
      state.locked = false;
      input.disabled = false;
      $("quiz-submit").disabled = false;
      return;
    }

    state.wrong += 1;
    const yours = r.input ? `你写的是「${r.input}」` : "这题跳过了";
    const tail = r.retry_gave_up
      ? "这个词过了三遍还没记住，先放下，明天按记忆曲线再来"
      : r.retry
        ? "这一遍还是没对，再排到后面过一遍"
        : "已经排到后面，等会儿还要再过一遍";
    fb.className = "quiz-feedback bad";
    fb.innerHTML =
      '<span class="fb-head">还不对</span>' +
      `<div class="fb-word-line">${escapeHtml(r.word)}</div>` +
      senseHtml(r.meaning, 6) +
      `<span class="fb-note">${escapeHtml(yours)}，${tail}</span>`;
    $("quiz-reveal").hidden = true;
    $("quiz-next").hidden = false;
    $("quiz-next").focus();
    renderScore();
    loadDashboard();
  } catch (err) {
    const fb = $("quiz-feedback");
    fb.textContent = "提交失败：" + err;
    fb.className = "quiz-feedback bad";
    state.locked = false;
    input.disabled = false;
    $("quiz-submit").disabled = false;
  }
}

/* ================= 单词本 ================= */

async function loadWords() {
  try {
    const res = await fetch("/api/words" + bookQuery());
    if (!res.ok) throw new Error("HTTP " + res.status);
    const list = await res.json();
    $("words-count").textContent = `共 ${list.length} 个`;
    $("words-body").innerHTML = list
      .map(
        (w, i) => `<tr>
          <td>${i + 1}</td>
          <td class="w">${escapeHtml(w.word)}</td>
          <td>${senseHtml(w.meaning, 4)}</td>
          <td>${w.correct_count}</td>
          <td>${w.wrong_count}</td>
          <td>${w.review_count}</td>
          <td>${escapeHtml(w.next_review) || "还没安排"}</td>
        </tr>`
      )
      .join("");
  } catch (err) {
    console.error("加载单词本失败", err);
  }
}

/* ================= 统计 ================= */

async function loadStats() {
  try {
    const res = await fetch("/api/stats" + bookQuery());
    if (!res.ok) throw new Error("HTTP " + res.status);
    const s = await res.json();
    $("s-total").textContent = s.total;
    $("s-learned").textContent = s.learned;
    $("s-mastered").textContent = s.mastered;
    $("s-accuracy").textContent = s.accuracy;
    $("stats-note").textContent =
      `今天答了 ${s.today_logs} 次，答对 ${s.today_right} 次，答错 ${s.today_wrong} 次；` +
      `还没练过 ${s.untouched} 个词。`;
  } catch (err) {
    console.error("加载统计失败", err);
  }
}

/* ================= 记忆强度 / 遗忘曲线 ================= */

async function loadMemory() {
  try {
    const res = await fetch("/api/memory" + bookQuery());
    if (!res.ok) throw new Error("HTTP " + res.status);
    const d = await res.json();
    const s = d.summary || {};
    const b = s.buckets || {};
    $("m-avg").textContent = s.average_strength ?? "-";
    $("m-strong").textContent = b.strong ?? 0;
    $("m-medium").textContent = b.medium ?? 0;
    $("m-weak").textContent = b.weak ?? 0;

    const weakest = d.weakest || [];
    const badgeClass = (v) => (v < 50 ? "badge-weak" : v < 80 ? "badge-mid" : "badge-ok");
    $("weak-list").innerHTML = weakest.length
      ? weakest
          .map(
            (w) =>
              `<li><b>${escapeHtml(w.word)}</b>　${escapeHtml(fmtMeaning(w.meaning))}` +
              `　<span class="${badgeClass(w.strength)}">${w.strength}%</span></li>`
          )
          .join("")
      : '<li class="muted">还没有复习过的词</li>';

    // 全都还很牢的时候，别用“抢救”吓人
    const lowest = weakest.length
      ? Math.min.apply(null, weakest.map((w) => w.strength))
      : 100;
    const title = document.querySelector("#view-stats .sub-title");
    if (title) {
      title.textContent =
        lowest >= 80
          ? "记忆最弱的几个词（目前都还牢固）"
          : "最该抢救的词（强度最低）";
    }

    if (!d.sample || !d.curve || !d.curve.length) {
      $("memory-empty").hidden = false;
      $("curve-wrap").hidden = true;
      return;
    }
    $("memory-empty").hidden = true;
    $("curve-wrap").hidden = false;
    drawCurve(d);
  } catch (err) {
    console.error("加载记忆数据失败", err);
  }
}

function drawCurve(d) {
  const W = 620, H = 240, L = 48, R = 18, T = 18, B = 34;
  const pts = d.curve;
  const maxDay = pts[pts.length - 1].day || 30;
  const X = (day) => L + (day / maxDay) * (W - L - R);
  const Y = (r) => T + (1 - r) * (H - T - B);

  let s = "";
  [0, 0.25, 0.5, 0.75, 1].forEach((r) => {
    s += `<line x1="${L}" y1="${Y(r).toFixed(1)}" x2="${W - R}" y2="${Y(r).toFixed(1)}" class="grid"/>`;
    s += `<text x="${L - 8}" y="${(Y(r) + 4).toFixed(1)}" text-anchor="end" class="tick">${Math.round(r * 100)}%</text>`;
  });

  s += `<line x1="${L}" y1="${Y(0.5).toFixed(1)}" x2="${W - R}" y2="${Y(0.5).toFixed(1)}" class="warn"/>`;
  s += `<text x="${W - R}" y="${(Y(0.5) - 7).toFixed(1)}" text-anchor="end" class="tick-warn">50% 复习线</text>`;

  const path = pts
    .map((p, i) => `${i ? "L" : "M"}${X(p.day).toFixed(1)},${Y(p.retention).toFixed(1)}`)
    .join(" ");
  s += `<path d="${path} L${X(maxDay).toFixed(1)},${Y(0).toFixed(1)} L${X(0).toFixed(1)},${Y(0).toFixed(1)} Z" class="area"/>`;
  s += `<path d="${path}" class="curve"/>`;
  s += `<circle cx="${X(0).toFixed(1)}" cy="${Y(pts[0].retention).toFixed(1)}" r="5" class="dot"/>`;

  const step = Math.max(1, Math.round(maxDay / 4));
  for (let v = 0; v <= maxDay; v += step) {
    s += `<text x="${X(v).toFixed(1)}" y="${H - 12}" text-anchor="middle" class="tick">${v}天</text>`;
  }
  if (maxDay % step !== 0) {
    s += `<text x="${X(maxDay).toFixed(1)}" y="${H - 12}" text-anchor="middle" class="tick">${maxDay}天</text>`;
  }

  $("memory-curve").innerHTML = s;
  $("curve-title").textContent =
    `样本词 ${d.sample.word}，${fmtMeaning(d.sample.meaning)}，现在强度 ${d.sample.strength}%，${d.sample.stage}`;

  const half = Math.max(1, Math.round(Math.log(2) * d.sample.stability));
  $("curve-note").textContent =
    `公式 R = e^(−t/S)：稳定性 S = ${d.sample.stability} 天，` +
    `当前复习间隔 ${d.sample.interval_days} 天，EF = ${d.sample.ef}。` +
    `不再复习的话约第 ${half} 天掉到 50%，正好是再练一次的时机。`;
}

/* ================= 词典查询 ================= */

async function lookupDict() {
  const input = $("dict-input");
  const word = (input.value || "").trim();
  const note = $("dict-note");
  const card = $("dict-result-card");

  if (!word) {
    note.textContent = "先输入一个英文单词";
    return;
  }

  try {
    const res = await fetch("/api/dict?word=" + encodeURIComponent(word));
    const d = await res.json();
    if (!res.ok) {
      card.hidden = true;
      const guess =
        d.suggest && d.suggest.length
          ? `　你是不是想查：${d.suggest.join("、")}`
          : "";
      note.textContent = (d.error || "查询失败") + guess;
      return;
    }

    $("dict-word").textContent = d.word;
    $("dict-phonetic").textContent = d.phonetic ? `/ ${d.phonetic} /` : "";
    $("dict-trans").innerHTML =
      (d.translations || [])
        .map((t) => `<li>${escapeHtml(t)}</li>`)
        .join("") || `<li class="muted">（没有中文释义）</li>`;
    $("dict-def").textContent = (d.definitions || []).join("；") || "";

    const meta = [];
    if (d.pos) meta.push("词性：" + d.pos);
    if (d.collins_star) meta.push("柯林斯星级：" + d.collins_star);
    $("dict-tags").textContent = meta.join("　");

    card.hidden = false;
    note.textContent = "离线词库（ECDICT 考试词条子集），不需要联网。";
  } catch (err) {
    note.textContent = "查询失败：" + err;
  }
}

$("dict-btn").addEventListener("click", lookupDict);
$("dict-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") lookupDict();
});

/* ================= 设置 ================= */

async function loadSettings() {
  try {
    const res = await fetch("/api/settings");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const s = await res.json();
    $("set-new").value = s.daily_goal_new;
    $("set-review").value = s.daily_goal_review;
    $("settings-pre").textContent = JSON.stringify(s, null, 2);

    // 按实际的新词/复习数反推比例，避免显示和数字对不上
    const n = s.daily_goal_new || 0;
    const rev = s.daily_goal_review || 0;
    const actual = n > 0 ? rev / n : s.daily_ratio || 2.5;
    syncRatioUI(Math.round(actual * 100) / 100);

    refreshResetSummary();
    syncOrderUI(s.order_mode || "review_first");
    if ($("brand-team")) $("brand-team").textContent = s.team_name || "Group 5";
    fillAiConfig(s);
    loadClock();
  } catch (err) {
    $("settings-pre").textContent = "加载失败：" + err;
  }
}

/* ---------------- AI 讲解接口 ---------------- */

// 没填过的时候先把常用的填上，省得手打地址和模型名
const AI_DEFAULT = { base_url: "https://api.deepseek.com/v1", model: "deepseek-flash" };

function fillAiConfig(s) {
  if ($("ai-base")) $("ai-base").value = s.llm_base_url || AI_DEFAULT.base_url;
  if ($("ai-model")) $("ai-model").value = s.llm_model || AI_DEFAULT.model;
  if ($("ai-key")) $("ai-key").value = s.llm_api_key || "";
}

async function saveAiConfig(payload) {
  const fb = $("ai-feedback");
  try {
    const res = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        llm_base_url: payload.base_url,
        llm_api_key: payload.key,
        llm_model: payload.model,
      }),
    });
    const s = await res.json();
    if (payload.key) {
      fb.textContent = `已保存，讲解走 ${payload.model || "这个接口"}。答题页点「AI 讲讲这个词」看看。`;
      fb.className = "quiz-feedback good";
    } else {
      fb.textContent = "已清掉，讲解走本地模板。";
      fb.className = "quiz-feedback skipped";
    }
    fillAiConfig(s);
    return true;
  } catch (err) {
    fb.textContent = "保存失败：" + err;
    fb.className = "quiz-feedback bad";
    return false;
  }
}

$("ai-save").addEventListener("click", () => {
  saveAiConfig({
    base_url: $("ai-base").value.trim(),
    model: $("ai-model").value.trim(),
    key: $("ai-key").value.trim(),
  });
});

$("ai-clear").addEventListener("click", () => {
  $("ai-key").value = "";
  saveAiConfig({ base_url: "", model: "", key: "" });
});

$("ai-test").addEventListener("click", async () => {
  const fb = $("ai-feedback");
  const btn = $("ai-test");
  // 先按当前输入存的再测，省得忘了点保存
  const ok = await saveAiConfig({
    base_url: $("ai-base").value.trim(),
    model: $("ai-model").value.trim(),
    key: $("ai-key").value.trim(),
  });
  if (!ok) return;
  btn.disabled = true;
  btn.textContent = "在测";
  try {
    const res = await fetch("/api/llm-test", { method: "POST" });
    const d = await res.json();
    fb.textContent = d.ok ? d.message : "没通：" + d.message;
    fb.className = d.ok ? "quiz-feedback good" : "quiz-feedback bad";
  } catch (err) {
    fb.textContent = "测不了：" + err;
    fb.className = "quiz-feedback bad";
  } finally {
    btn.disabled = false;
    btn.textContent = "测一下";
  }
});

/* ---------------- 复习 : 新词 的比例 ---------------- */
const RATIO_HINTS = {
  "2.5": "默认档：20 个新词配 50 个复习。前期负担稳，推荐。",
  "3": "复习偏多：忘得快，或者想把旧词先夯实时选它。",
  "2": "复习偏少：新词推得快，旧词掉得也快，适合时间紧的阶段。",
  "1": "不推荐：新词和复习一样多，学到几百词之后每天会滚不完。",
};

function currentRatio() {
  const r = parseFloat(state.ratio);
  return Number.isFinite(r) && r > 0 ? r : 2.5;
}

function syncRatioUI(ratio) {
  const r = parseFloat(ratio) || 2.5;
  state.ratio = String(r);

  let matched = false;
  document.querySelectorAll("#ratio-row .ratio-chip").forEach((btn) => {
    const on = Math.abs(parseFloat(btn.dataset.ratio) - r) < 0.05;
    btn.classList.toggle("active", on);
    if (on) matched = true;
  });

  const hint = $("ratio-hint");
  if (hint) {
    hint.textContent = matched
      ? RATIO_HINTS[String(r)] || ""
      : `当前是 ${r.toFixed(1)} : 1，不在这几个常用档里。点上面的档位可以换成推荐比例。`;
  }
}

function recalcReview() {
  const n = Math.max(0, parseInt($("set-new").value, 10) || 0);
  $("set-review").value = Math.round(n * currentRatio());
}

document.querySelectorAll("#ratio-row .ratio-chip").forEach((btn) => {
  btn.addEventListener("click", () => {
    syncRatioUI(btn.dataset.ratio);
    recalcReview();
  });
});

$("set-new").addEventListener("input", recalcReview);

/* ---------------- 出题顺序 ---------------- */

const ORDER_HINTS = {
  review_first: "先复习后新词：先把到期的旧词稳住，再练新的。",
  new_first: "先新词后复习：先把今天的新词推完，剩下时间做复习。",
  mixed: "两个交替：这次复习，下次新词，两边都在往前走。",
};

function syncOrderUI(mode) {
  const m = ORDER_HINTS[mode] ? mode : "review_first";
  state.order = m;
  let matched = false;
  document.querySelectorAll("#order-row .ratio-chip").forEach((btn) => {
    const on = btn.dataset.order === m;
    btn.classList.toggle("active", on);
    if (on) matched = true;
  });
  const hint = $("order-hint");
  if (hint) hint.textContent = ORDER_HINTS[m] || "";
  return matched;
}

document.querySelectorAll("#order-row .ratio-chip").forEach((btn) => {
  btn.addEventListener("click", async () => {
    syncOrderUI(btn.dataset.order);
    try {
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ order_mode: btn.dataset.order }),
      });
      if (!res.ok) throw new Error("HTTP " + res.status);
    } catch (err) {
      const hint = $("order-hint");
      if (hint) hint.textContent = "保存失败：" + err;
    }
  });
});

/* ================= 每日一句 ================= */

async function loadQuote() {
  const el = $("daily-quote");
  if (!el) return;
  try {
    const res = await fetch("/api/quote", { cache: "no-store" });
    const d = await res.json();
    el.innerHTML = d.author
      ? `${d.text}<span class="q-author">${d.author}</span>`
      : d.text;
  } catch (err) {
    el.textContent = "";
  }
}

/* ================= 重置学习进度 ================= */

let resetArm = { id: "", timer: null };

async function refreshResetSummary() {
  const el = $("reset-summary");
  if (!el) return;
  try {
    const res = await fetch("/api/books");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const list = await res.json();
    const cur = list.find((b) => b.book === state.book) || list[0];
    if (!cur) {
      el.textContent = "";
      return;
    }
    el.textContent =
      `${cur.book} 共 ${cur.total} 个词，已经练过 ${cur.learned} 个。` +
      `重置只清学习记录，单词和释义都留着。`;
  } catch (err) {
    el.textContent = "";
  }
}

function disarmReset() {
  const btn = resetArm.id ? $(resetArm.id) : null;
  if (btn) {
    btn.textContent = btn.dataset.label || btn.textContent;
    btn.classList.remove("btn-danger");
  }
  clearTimeout(resetArm.timer);
  resetArm = { id: "", timer: null };
}

async function doReset(book) {
  const fb = $("reset-feedback");
  try {
    const res = await fetch("/api/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(book ? { book } : {}),
    });
    const r = await res.json();
    if (!res.ok) throw new Error(r.error || "HTTP " + res.status);

    fb.className = "quiz-feedback good";
    fb.innerHTML =
      '<span class="fb-head">已经清空</span>' +
      `<span class="fb-body">${r.reset_words} 个词回到未学状态，` +
      `清掉 ${r.cleared_logs} 条练习记录，现在可以从第一个词重新开始</span>`;

    state.skippedIds = [];
    state.right = 0;
    state.wrong = 0;
    renderScore();
    await loadBooks(state.book);
    refreshResetSummary();
    loadDashboard();
    loadQuestion();
  } catch (err) {
    fb.className = "quiz-feedback bad";
    fb.textContent = "重置失败：" + err;
  }
}

function bindResetButton(id, getBook) {
  const btn = $(id);
  if (!btn) return;
  btn.addEventListener("click", async () => {
    if (resetArm.id !== id) {
      disarmReset();
      btn.dataset.label = btn.textContent;
      btn.textContent = "再点一次就清空";
      btn.classList.add("btn-danger");
      resetArm.id = id;
      resetArm.timer = setTimeout(disarmReset, 4000);
      return;
    }
    disarmReset();
    await doReset(getBook());
  });
}

bindResetButton("reset-book", () => state.book);
bindResetButton("reset-all", () => null);

/* ================= 模拟日期 ================= */

async function loadClock() {
  try {
    const res = await fetch("/api/clock");
    const d = await res.json();
    const tag = $("clock-tag");
    if (tag) {
      tag.hidden = !d.simulated;
      tag.textContent = d.simulated ? "模拟 " + d.today : "";
    }
    const note = $("clock-note");
    if (note) {
      note.textContent = d.simulated
        ? `现在按 ${d.today} 算，真实日期还是 ${d.real}。`
        : `现在按 ${d.today} 算，跟真实日期一致。`;
    }
  } catch (err) {
    /* 读不到就保持原样 */
  }
}

async function travelTo(body) {
  const fb = $("clock-feedback");
  try {
    const res = await fetch("/api/clock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || "HTTP " + res.status);
    await loadClock();
    await loadDashboard();
    await loadQuestion();
    if (fb) {
      fb.className = "quiz-feedback good";
      fb.textContent = d.simulated
        ? `已切到 ${d.today}，回今日学习就能看到该复习的词。`
        : "已回到真实日期。";
    }
  } catch (err) {
    if (fb) {
      fb.className = "quiz-feedback bad";
      fb.textContent = "切换失败：" + err;
    }
  }
}

if ($("clock-tomorrow")) {
  $("clock-tomorrow").addEventListener("click", () => travelTo({ days: 1 }));
  $("clock-week").addEventListener("click", () => travelTo({ days: 7 }));
  $("clock-reset").addEventListener("click", () => travelTo({ reset: true }));
}

/* ================= 自定义近义词表 ================= */

function renderAcceptedSynonyms(items) {
  const body = $("syn-accepted-body");
  const wrap = $("syn-accepted-wrap");
  const empty = $("syn-accepted-empty");
  if (!body || !wrap || !empty) return;

  body.textContent = "";
  const rows = Array.isArray(items) ? items : [];
  for (const item of rows) {
    const row = document.createElement("tr");
    const wordCell = document.createElement("td");
    wordCell.textContent = item.word || "";
    row.appendChild(wordCell);

    const answerCell = document.createElement("td");
    const editor = document.createElement("div");
    editor.className = "field synonym-edit-field";
    const input = document.createElement("input");
    input.type = "text";
    input.value = item.answer || "";
    input.setAttribute("aria-label", `${item.word || ""} 的确认答案`);
    editor.appendChild(input);
    answerCell.appendChild(editor);
    row.appendChild(answerCell);

    const senseCell = document.createElement("td");
    senseCell.textContent = item.sense || "";
    row.appendChild(senseCell);

    const actions = document.createElement("td");
    const save = document.createElement("button");
    save.type = "button";
    save.className = "btn btn-sm";
    save.textContent = "保存";
    save.addEventListener("click", () => {
      saveAcceptedSynonym(item, input.value.trim());
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "btn btn-sm btn-danger";
    remove.textContent = "删除";
    remove.addEventListener("click", () => {
      deleteAcceptedSynonym(item);
    });
    actions.append(save, remove);
    row.appendChild(actions);
    body.appendChild(row);
  }
  wrap.hidden = rows.length === 0;
  empty.hidden = rows.length > 0;
}

async function changeAcceptedSynonym(method, item, replacement) {
  const feedback = $("syn-feedback");
  const payload = {
    word: item.word,
    answer: item.answer,
    sense: item.sense,
  };
  if (replacement !== undefined) payload.replacement = replacement;
  try {
    const res = await fetch("/api/synonyms/accepted", {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    renderAcceptedSynonyms(data.accepted_synonyms);
    feedback.textContent = method === "PUT" ? "单词级答案已更新。" : "单词级答案已删除。";
    feedback.className = "quiz-feedback good";
  } catch (err) {
    feedback.textContent = "操作失败：" + err;
    feedback.className = "quiz-feedback bad";
  }
}

function saveAcceptedSynonym(item, replacement) {
  if (!replacement) {
    const feedback = $("syn-feedback");
    feedback.textContent = "确认答案不能为空。";
    feedback.className = "quiz-feedback bad";
    return;
  }
  changeAcceptedSynonym("PUT", item, replacement);
}

function deleteAcceptedSynonym(item) {
  if (!window.confirm(`删除「${item.word}」的确认答案「${item.answer}」？`)) return;
  changeAcceptedSynonym("DELETE", item);
}

async function loadSynonyms() {
  const info = $("syn-extra");
  if (!info) return;
  try {
    const res = await fetch("/api/synonyms");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const d = await res.json();
    $("syn-text").value = d.text || "";
    renderAcceptedSynonyms(d.accepted_synonyms);
    info.textContent =
      `内置 ${d.builtin_groups} 组，你自定义的 ${d.extra_groups} 组，合计 ${d.total_groups} 组在生效。`;
    const sem = $("sem-status");
    if (sem) {
      const c = d.cilin || {};
      sem.textContent = c.available
        ? `同义词词林已启用：${c.groups} 个词群、${c.words} 个词条，判分时按语义算相似度。`
        : "同义词词林未加载（data/cilin.txt 不存在），当前只按字面和近义词表判分。";
    }
  } catch (err) {
    info.textContent = "读取失败：" + err;
  }
}

$("syn-save").addEventListener("click", async () => {
  const fb = $("syn-feedback");
  try {
    const res = await fetch("/api/synonyms", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: $("syn-text").value }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || "HTTP " + res.status);

    fb.className = "quiz-feedback good";
    fb.innerHTML =
      '<span class="fb-head">已经生效</span>' +
      `<span class="fb-body">解析出 ${d.parsed} 组，自定义共 ${d.extra_groups} 组，` +
      `加上内置合计 ${d.total_groups} 组。现在就可以去背单词里试。</span>`;
    $("syn-extra").textContent =
      `内置 ${d.total_groups - d.extra_groups} 组，你自定义的 ${d.extra_groups} 组，合计 ${d.total_groups} 组在生效。`;
  } catch (err) {
    fb.className = "quiz-feedback bad";
    fb.textContent = "保存失败：" + err;
  }
});

$("set-save").addEventListener("click", async () => {
  const fb = $("set-feedback");
  const payload = {
    daily_goal_new: parseInt($("set-new").value, 10) || 0,
    daily_goal_review: parseInt($("set-review").value, 10) || 0,
    daily_ratio: currentRatio(),
  };
  try {
    const res = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const s = await res.json();
    fb.textContent =
      `已保存。每天新词 ${s.daily_goal_new} 个，复习 ${s.daily_goal_review} 个，` +
      `一天最多 ${s.daily_goal_new + s.daily_goal_review} 题`;
    fb.className = "quiz-feedback good";
    $("settings-pre").textContent = JSON.stringify(s, null, 2);
    loadDashboard();
  } catch (err) {
    fb.textContent = "保存失败：" + err;
    fb.className = "quiz-feedback bad";
  }
});

/* ================= 导入词本 ================= */

$("btn-import").addEventListener("click", () => {
  $("import-book").value = "";
  $("import-csv").value = "";
  $("import-file").value = "";
  const fb = $("import-feedback");
  fb.textContent = "";
  fb.className = "quiz-feedback";
  showView("import");
});

$("import-file").addEventListener("change", (e) => {
  const file = e.target.files && e.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    $("import-csv").value = String(reader.result || "");
    if (!$("import-book").value) {
      $("import-book").value = file.name.replace(/\.[^.]+$/, "");
    }
  };
  reader.readAsText(file, "UTF-8");
});

$("import-cancel").addEventListener("click", () => showView("today"));

$("import-submit").addEventListener("click", async () => {
  const fb = $("import-feedback");
  const csv = $("import-csv").value;
  const book = $("import-book").value.trim();

  if (!csv.trim()) {
    fb.textContent = "先把 CSV 粘进来，或者选一个文件";
    fb.className = "quiz-feedback bad";
    return;
  }
  if (!book) {
    fb.textContent = "给这个词本起个名字（比如「考研核心800」）";
    fb.className = "quiz-feedback bad";
    return;
  }

  fb.textContent = "导入中…";
  fb.className = "quiz-feedback";

  try {
    const res = await fetch("/api/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ csv: csv, book: book }),
    });
    const r = await res.json();
    if (r.error) {
      fb.textContent = r.error;
      fb.className = "quiz-feedback bad";
      return;
    }
    fb.textContent =
      `导入完成。「${r.book}」新增 ${r.inserted} 个词，` +
      `跳过重复 ${r.skipped} 个，无效行 ${r.invalid} 个，现在共 ${r.total} 个`;
    fb.className = "quiz-feedback good";
    await loadBooks(r.book);
    setTimeout(() => showView("today"), 1200);
  } catch (err) {
    fb.textContent = "导入失败：" + err;
    fb.className = "quiz-feedback bad";
  }
});

/* ================= 词本选择页 ================= */

async function loadBookCards() {
  const grid = $("book-grid");
  try {
    const res = await fetch("/api/books");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const list = await res.json();

    const cards = list.map((b) => {
      const pct = b.total ? Math.round((b.learned / b.total) * 100) : 0;
      const on = b.book === state.book ? " on" : "";
      return `<div class="book-card${on}" data-book="${escapeHtml(b.book)}">
        <div class="book-name">${escapeHtml(b.book)}</div>
        <div class="book-num">${b.total} 词</div>
        <div class="book-sub">已学 ${b.learned}，掌握 ${b.mastered}</div>
        <div class="bar"><i style="width:${pct}%"></i></div>
        <div class="book-pct">${pct}%</div>
      </div>`;
    });

    cards.push(
      `<div class="book-card add" id="book-add"><div class="book-plus">＋</div><div class="book-sub">导入自己的词本</div></div>`
    );
    grid.innerHTML = cards.join("");

    grid.querySelectorAll(".book-card[data-book]").forEach((el) => {
      el.addEventListener("click", async () => {
        state.book = el.dataset.book;
        localStorage.setItem(BOOK_KEY, state.book);
        await loadBooks(state.book);
        showView("today");
      });
    });
    const add = $("book-add");
    if (add) add.addEventListener("click", () => showView("import"));
  } catch (err) {
    grid.innerHTML = `<p class="muted">加载词本失败：${escapeHtml(err)}</p>`;
  }
}

/* ================= 事件绑定 ================= */

$("quiz-submit").addEventListener("click", () => submitAnswer(false));
$("quiz-skip").addEventListener("click", () => submitAnswer(true));
$("quiz-reveal").addEventListener("click", () => submitAnswer(false, true));
$("quiz-explain").addEventListener("click", showTutor);
$("quiz-drill").addEventListener("click", showDrill);
$("quiz-question").addEventListener("click", showQuestion);
$("chat-send").addEventListener("click", sendChat);
$("chat-message").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    sendChat();
  }
});
$("quiz-accept").addEventListener("click", () => submitAnswer(false, false, true));
$("quiz-next").addEventListener("click", () => {
  // 判错还没落库时，「下一个」就是确认按错记录
  if (state.pendingForce) {
    state.pendingForce = false;
    submitAnswer(false, true);
    return;
  }
  loadQuestion();
});

$("quiz-extra").addEventListener("click", async () => {
  const btn = $("quiz-extra");
  btn.disabled = true;
  btn.textContent = "正在加…";
  try {
    const res = await fetch("/api/extra", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ book: state.book || null }),
    });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || "HTTP " + res.status);

    // 先把进度条分母改掉，别让人以为额度满了还在硬出题
    if (state.dash) {
      state.dash.goal_new = d.goal_new;
      state.dash.goal_review = d.goal_review;
      renderProgress("review", state.dash.done_review || 0, d.goal_review);
      renderProgress("new", state.dash.done_new || 0, d.goal_new);
    }

    await loadDashboard();
    await loadQuestion();

    // 复习加不满不是出错：能复习的词就那么多。
    // 说清楚现在卡在哪、学完这一组会涨到多少，别让人以为按钮点了没反应。
    if (!d.added_review && d.added_new > 0) {
      const fb = $("quiz-feedback");
      fb.className = "quiz-feedback";
      fb.textContent =
        `加了 ${d.added_new} 个新词。能复习的词一共 ${d.pool} 个，` +
        `复习已经排到 ${d.pool} 道了；这 ${d.added_new} 个词学完，复习会自动跟着往上加。`;
    }
  } catch (err) {
    $("quiz-feedback").className = "quiz-feedback bad";
    $("quiz-feedback").textContent = "加不了：" + err;
  } finally {
    btn.disabled = false;
    btn.textContent = "再学一组";
  }
});
$("quiz-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    submitAnswer(false);
  }
});

/* ================= 启动 ================= */

(async function init() {
  await loadBooks();
  loadClock();
  loadQuote();
  // 天数和轮次是全站都要显示的，不只在今日学习页
  loadDashboard();
  // 支持用 #today / #stats 直达，刷新后也留在当前页
  const hash = (location.hash || "").replace("#", "");
  showView(VIEWS.includes(hash) ? hash : "books");
})();

window.addEventListener("hashchange", () => {
  const hash = (location.hash || "").replace("#", "");
  if (VIEWS.includes(hash)) showView(hash);
});
