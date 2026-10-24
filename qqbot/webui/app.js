/* 大肥鱼控制台 · 前端逻辑（无构建，原生 JS） */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const TOKEN_KEY = "dafeiyu.console.token";
  const PERSONA_KEY = "dafeiyu.console.persona";
  const PERSONA_PATHS = [
    "/api/state",
    "/api/mind",
    "/api/memory",
    "/api/memory/events",
    "/api/memory/days",
    "/api/memory/memo",
    "/api/traits",
    "/api/life",
    "/api/stickerbook",
    "/api/brain",
    "/api/social/feeds",
    "/api/presence",
    "/api/diaries",
  ];

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    view: "dash",
    friends: [],
    currentUid: null,
    currentName: "",
    lastMessageId: 0,
    selfId: null,
    mindTimer: null,
    diaryDay: null,
    diaryDays: [],
    persona: localStorage.getItem(PERSONA_KEY) || "",
    personas: [],
  };

  /* ---------------- 基础工具 ---------------- */
  const esc = (value) =>
    String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const fmtTime = (ts) => {
    if (!ts) return "—";
    const d = new Date(Number(ts) * 1000);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    const pad = (n) => String(n).padStart(2, "0");
    return sameDay ? `${pad(d.getHours())}:${pad(d.getMinutes())}` : `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };

  const fmtDays = (ts) => {
    if (!ts) return "—";
    const d = new Date(Number(ts) * 1000);
    const days = Math.floor((Date.now() - d.getTime()) / 86400000);
    if (days <= 0) return "今天";
    if (days === 1) return "昨天";
    return `${days} 天前`;
  };

  const pct = (v) => Math.max(0, Math.min(1, Number(v) || 0));

  const nameOf = (uid) => {
    const hit = (state.friends || []).find((f) => String(f.user_id) === String(uid));
    return hit ? hit.remark || hit.nickname || String(uid) : String(uid);
  };

  let toastTimer = null;
  const toast = (message, isError = false) => {
    const el = $("#toast");
    el.textContent = message;
    el.className = `toast show${isError ? " err" : ""}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.className = "toast"), 2600);
  };

  async function api(path, { method = "GET", body, params, raw = false } = {}) {
    const url = new URL(path, location.origin);
    const scoped = method === "GET" && PERSONA_PATHS.some((item) => url.pathname === item);
    if (scoped && state.persona && !(params && params.persona)) {
      url.searchParams.set("persona", state.persona);
    }
    if (params) {
      Object.entries(params).forEach(([k, v]) => {
        if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
      });
    }
    const res = await fetch(url, {
      method,
      headers: {
        Authorization: `Bearer ${state.token}`,
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (res.status === 401) {
      lock();
      throw new Error("token 无效，请重新解锁");
    }
    if (!res.ok) {
      let detail = `${res.status}`;
      try {
        const data = await res.json();
        detail = data.detail || JSON.stringify(data).slice(0, 160);
      } catch (_) { /* ignore */ }
      throw new Error(detail);
    }
    return raw ? res : res.json();
  }

  /* ---------------- 解锁 ---------------- */
  function lock() {
    state.token = "";
    localStorage.removeItem(TOKEN_KEY);
    $("#app").hidden = true;
    $("#gate").hidden = false;
    $("#gate-msg").textContent = "";
    $("#token").value = "";
  }

  async function unlock(token) {
    state.token = token.trim();
    const msg = $("#gate-msg");
    msg.textContent = "";
    if (!state.token) {
      msg.textContent = "先把 token 填上";
      return;
    }
    try {
      await api("/api/state");
      localStorage.setItem(TOKEN_KEY, state.token);
      $("#gate").hidden = true;
      $("#app").hidden = false;
      start();
    } catch (err) {
      msg.textContent = `进不去：${err.message}`;
    }
  }

  /* ---------------- 导航 ---------------- */
  function switchView(view) {
    state.view = view;
    $$(".nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.view === view));
    $$(".view").forEach((el) => el.classList.toggle("active", el.id === `view-${view}`));
    if (view === "dash") loadDash();
    if (view === "chat") { loadFriends().then(() => loadMemo()); }
    if (view === "mind") loadMind();
    if (view === "control") loadControl();
    if (view === "media") loadMedia();
    if (view === "diary") loadDiaryList();
  }

  /* ---------------- 总览 ---------------- */
  function renderPresence(cur) {
    if (!cur) {
      $("#presence-when").textContent = "—";
      $("#presence-place").textContent = "—";
      $("#presence-doing").textContent = "还没有状态，等一次心跳";
      $("#presence-energy").textContent = "";
      $("#presence-progress").style.width = "0%";
      $("#presence-interrupt").textContent = "";
      return;
    }
    const left = Math.max(0, Math.round(((cur.until || 0) - Date.now() / 1000) / 60));
    $("#presence-when").textContent = left ? `还有约 ${left} 分钟` : "差不多该换场景了";
    $("#presence-place").textContent = cur.place || "—";
    $("#presence-doing").textContent = cur.doing || "—";
    const energy = cur.energy ? `精力 ${cur.energy}` : "";
    const progress = Number(cur.progress || 0);
    $("#presence-energy").textContent = progress ? `${energy} · ${progress}%` : energy;
    $("#presence-progress").style.width = `${Math.max(0, Math.min(100, progress))}%`;
    $("#presence-interrupt").textContent = cur.interrupt ? `被打断时：「${cur.interrupt}」` : "";
  }

  async function loadDash() {
    try {
      const [stateData, mind, brain, traffic, life, recent, friends, presence] = await Promise.all([
        api("/api/state"),
        api("/api/mind"),
        api("/api/brain"),
        api("/api/traffic"),
        api("/api/life"),
        api("/api/messages", { params: { limit: 8 } }),
        api("/api/friends").catch(() => []),
        api("/api/presence").catch(() => null),
      ]);
      if (Array.isArray(friends)) state.friends = friends;
      renderPresence(presence && presence.current);

      const gw = stateData.gateway || {};
      const db = stateData.db || {};
      state.selfId = gw.self_id ? String(gw.self_id) : state.selfId;
      setConn(gw.connected, gw.self_id);
      $("#dash-account").textContent = gw.self_id || "—";
      $("#dash-account-sub").textContent = gw.connected ? `已连接 · 事件 ${gw.event_count ?? 0}` : "尚未连接网关";
      const inCount = db.inbound ?? "—";
      const outCount = db.outbound ?? "—";
      $("#dash-msgs").textContent = `${inCount} / ${outCount}`;
      $("#dash-msgs-sub").textContent = "累计收到 / 她发出";
      const auto = mind.autoreply || {};
      $("#dash-auto").textContent = brain.enabled ? "开" : "关";
      $("#dash-auto-sub").textContent = `防抖 ${brain.gap ?? "—"}s · 思考 ${brain.think ? `${brain.think.min}~${brain.think.max}s` : "—"}`;
      const bt = traffic.brain || {};
      $("#dash-brain").textContent = `${bt.inflight ?? 0} / ${bt.max_concurrency ?? "—"}`;
      const replies = traffic.replies || {};
      $("#dash-brain-sub").textContent = `已回 ${replies.replied ?? 0} 条 · ${brain.model ?? "—"}`;

      renderMood(mind.mood || {});
      renderTraits(mind.personality || {});
      renderLife(life);
      renderMiniFeed(recent.messages || []);
      $("#topmeta").innerHTML = `<span>${esc(mind.persona?.name || "—")}</span><span>DB ${db.messages ?? "—"} 条</span><span>${esc(fmtTime(Date.now() / 1000))}</span>`;
      setPersona(mind.persona?.name, mind.persona?.slug);
    } catch (err) {
      toast(`总览加载失败：${err.message}`, true);
    }
  }

  function setConn(connected, selfId) {
    const el = $("#conn");
    el.className = `conn ${connected ? "on" : "off"}`;
    el.querySelector("span").textContent = connected ? `在线 · ${selfId ?? ""}` : "网关离线";
  }

  function renderInitiative(data) {
    const box = $("#initiative-kv");
    const list = $("#initiative-list");
    if (!box || !list) return;
    if (!data || !data.status) {
      box.innerHTML = `<div class="kv"><span>状态</span><b>接口不可用</b></div>`;
      list.innerHTML = "";
      return;
    }
    const s = data.status;
    const u = (s.users || [])[0] || {};
    box.innerHTML = [
      ["开关", s.enabled ? "开" : "关（默认关）"],
      ["灰度", (s.users || []).map((x) => x.uid).join(", ") || "—"],
      ["阶段 / 温度", `${u.stage || "—"} · ${u.warmth ?? "—"}`],
      ["λ", `${u.lambda ?? "—"} 条/天`],
      ["今天", `已发 ${u.fired_today ?? 0}/${s.daily_max} · 情绪类 ${u.impulse_today ?? 0}`],
      ["温度系数", `${u.warmth_factor ?? "—"}`],
      ["护栏", u.can_fire ? "可以发" : (u.reason || "—")],
    ]
      .map(([k, v]) => `<div class="kv"><span>${k}</span><b>${esc(v)}</b></div>`)
      .join("");
    const items = [...(data.pending || []), ...(data.recent || [])].slice(0, 12);
    list.innerHTML = items.length
      ? items
          .map(
            (it) => `<div class="initiative-item">
              <span class="kind">${esc(it.kind)}</span>
              <span class="txt" title="${esc(it.content)}">${esc(it.content)}</span>
              <span class="status">${esc(it.status)}${it.reason ? " · " + esc(String(it.reason).slice(0, 18)) : ""}</span>
            </div>`
          )
          .join("")
      : `<div class="empty">还没有意图。她今天没什么想说的，或者开关还关着。</div>`;
    const dry = $("#initiative-dry");
    if (dry && !dry.dataset.bound) {
      dry.dataset.bound = "1";
      dry.addEventListener("click", async () => {
        dry.disabled = true;
        try {
          const out = await api("/api/initiative/tick?force=true&dry_run=true", { method: "POST" });
          const first = (out.results || [])[0] || {};
          toast(first.text ? `试生成：${first.text}` : `没生成：${first.skipped || first.error || "未知原因"}`);
          await loadControl();
        } catch (err) {
          toast(`试生成失败：${err.message}`, true);
        } finally {
          dry.disabled = false;
        }
      });
    }
  }

  function renderPersonas(data, friends) {
    const self = state.selfId;
    const items = data.items || [];
    const users = data.users || {};
    const grid = $("#persona-grid");
    if (grid) {
      grid.innerHTML = items
        .map((p) => {
          const rules = p.rules || {};
          const flags = [
            ["分条", rules.multi !== false],
            ["连续性", rules.continuity !== false],
          ]
            .map(([label, on]) => `<span class="flag ${on ? "" : "off"}">${label}${on ? "开" : "关"}</span>`)
            .join("");
          return `<div class="persona-card ${p.active ? "on" : ""}">
            <h3>${esc(p.name)}</h3>
            <div class="slug">${esc(p.slug)}${p.active ? " · 全局默认" : ""}</div>
            <div class="flags">${flags}</div>
          </div>`;
        })
        .join("");
    }
    const friendSel = $("#persona-friend");
    const targetSel = $("#persona-target");
    if (friendSel && targetSel) {
      const list = (friends || []).filter((f) => String(f.user_id) !== String(self));
      friendSel.innerHTML =
        `<option value="">全局默认（新好友）</option>` +
        list
          .map((f) => {
            const name = f.remark || f.nickname || f.user_id;
            const cur = users[String(f.user_id)] || data.active || "";
            return `<option value="${f.user_id}">${esc(name)} · ${esc(cur)}</option>`;
          })
          .join("");
      targetSel.innerHTML = items.map((p) => `<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join("");
    }
    const current = $("#persona-current");
    if (current) {
      const list = (friends || []).filter((f) => String(f.user_id) !== String(self));
      const rows = list.map((f) => {
        const name = f.remark || f.nickname || f.user_id;
        const cur = users[String(f.user_id)] || data.active || "—";
        return `${esc(name)} → ${esc(cur)}`;
      });
      current.textContent = rows.length ? `当前分配：${rows.join("　·　")}` : "还没有好友数据。";
    }
  }

  function personaName(slug) {
    const hit = (state.personas || []).find((item) => item.slug === slug);
    return hit ? hit.name : slug;
  }

  function setPersona(name, slug) {
    if (!name) return;
    $(".persona-name").textContent = name;
    $(".persona-avatar").textContent = name.slice(0, 1);
  }

  async function loadPersonaOptions() {
    try {
      const data = await api("/api/personas");
      state.personas = data.items || [];
      if (!state.personas.length) return;
      const hit = state.personas.find((item) => item.slug === state.persona);
      if (!hit) {
        state.persona = data.active || state.personas[0].slug;
        localStorage.setItem(PERSONA_KEY, state.persona);
      }
      const sel = $("#persona-view");
      sel.innerHTML = state.personas
        .map((item) => `<option value="${esc(item.slug)}">${esc(item.name)}</option>`)
        .join("");
      sel.value = state.persona;
      setPersona(personaName(state.persona), state.persona);
    } catch (err) {
      toast(`角色列表加载失败：${err.message}`, true);
    }
  }

  function renderMood(mood) {
    $("#mood-label").textContent = mood.label || "—";
    const rows = [
      ["愉悦", mood.valence, "warm"],
      ["唤醒", mood.arousal, ""],
      ["精力", mood.energy, "cool"],
    ];
    $("#mood-rows").innerHTML = rows
      .map(([label, value, cls]) => {
        const v = pct(value);
        return `<div class="mood-row"><b>${label}</b><div class="bar ${cls}"><i style="width:${v * 100}%"></i></div><span>${v.toFixed(2)}</span></div>`;
      })
      .join("");
    const note = mood.note || (mood.episode ? `情绪期：${mood.episode.reason || ""}` : "今天的心情还算平稳。");
    $("#mood-note").textContent = note;
  }

  const TRAIT_LABELS = {
    closeness: "亲近",
    talkativeness: "话量",
    sensitivity: "敏感",
    tsundere: "傲娇",
    stability: "稳定",
  };

  function renderTraits(persona) {
    const now = persona.now || {};
    const keys = Object.keys(TRAIT_LABELS);
    $("#trait-rows").innerHTML = keys
      .map((key) => {
        const v = pct((now[key] ?? 50) / 100);
        return `<div class="mood-row"><b>${TRAIT_LABELS[key]}</b><div class="bar"><i style="width:${v * 100}%"></i></div><span>${Math.round(now[key] ?? 50)}</span></div>`;
      })
      .join("");
    $("#trait-narrative").textContent = persona.narrative || "还没有写下自我叙事。";
  }

  function renderLife(life) {
    const plan = life.plan || {};
    $("#life-day").textContent = life.day || "—";
    const items = [];
    if (plan.mood_start) items.push(`醒来时：${plan.mood_start}`);
    (plan.plan || []).slice(0, 4).forEach((item) => items.push(item));
    if (plan.intention) items.push(`心里挂着：${plan.intention}`);
    (life.log || []).slice(-3).forEach((item) => items.push(`${item.kind}：${item.content}`));
    $("#life-list").innerHTML = items.length
      ? items.slice(0, 8).map((text) => `<li>${esc(text)}</li>`).join("")
      : `<li>今天还没有生活线记录</li>`;
  }

  function renderMiniFeed(messages) {
    if (!messages.length) {
      $("#mini-feed").innerHTML = `<div class="empty">还没有消息</div>`;
      return;
    }
    $("#mini-feed").innerHTML = messages
      .slice()
      .reverse()
      .map((m) => {
        const who = m.direction === "out" ? "她" : nameOf(m.user_id);
        const text = messageText(m);
        return `<div class="mini-item"><span class="t">${fmtTime(m.time)}</span><span class="who">${esc(who)}</span><span>${esc(text.slice(0, 60))}</span></div>`;
      })
      .join("");
  }

  function messageText(m) {
    const segments = Array.isArray(m.segments) ? m.segments : [];
    if (!segments.length) return m.raw_message || "";
    const parts = [];
    for (const seg of segments) {
      const type = seg.type;
      const data = seg.data || {};
      if (type === "text") parts.push(data.text || "");
      else if (type === "image") parts.push(data.summary ? `[图片：${data.summary}]` : "[图片]");
      else if (type === "face") parts.push("[表情]");
      else if (type === "mface") parts.push("[表情包]");
      else if (type === "record") parts.push("[语音]");
      else if (type === "video") parts.push("[视频]");
      else if (type === "file") parts.push(`[文件：${data.name || ""}]`);
      else if (type === "at") parts.push(`@${data.qq === "all" ? "全体" : data.qq}`);
      else if (type === "reply") continue;
      else parts.push(`[${type}]`);
    }
    return parts.join(" ").trim() || m.raw_message || "";
  }

  /* ---------------- 聊天 ---------------- */
  async function loadFriends() {
    try {
      if (!state.selfId) {
        const st = await api("/api/state").catch(() => null);
        if (st?.gateway?.self_id) state.selfId = String(st.gateway.self_id);
      }
      const list = await api("/api/friends");
      state.friends = (Array.isArray(list) ? list : list.friends || []).filter(
        (f) => String(f.user_id) !== String(state.selfId || "")
      );
      $("#friends-count").textContent = `${state.friends.length} 人`;
      $("#friend-list").innerHTML = state.friends
        .map((f) => {
          const name = f.remark || f.nickname || String(f.user_id);
          const active = String(f.user_id) === String(state.currentUid) ? " active" : "";
          return `<div class="friend${active}" data-uid="${f.user_id}" data-name="${esc(name)}">
            <div class="avatar">${esc(name.slice(0, 1))}</div>
            <div class="meta"><div class="name">${esc(name)}</div><div class="sub">${esc(String(f.user_id))}</div></div>
          </div>`;
        })
        .join("") || `<div class="empty">好友列表是空的</div>`;
      if (!state.currentUid && state.friends.length) {
        selectFriend(state.friends[0]);
      }
    } catch (err) {
      toast(`好友列表加载失败：${err.message}`, true);
    }
  }

  function selectFriend(friend) {
    state.currentUid = friend.user_id;
    state.currentName = friend.remark || friend.nickname || String(friend.user_id);
    $$(".friend").forEach((el) => el.classList.toggle("active", String(el.dataset.uid) === String(friend.user_id)));
    $("#chat-name").textContent = state.currentName;
    $("#chat-sub").textContent = `QQ ${friend.user_id} · 输入会以她的身份发出`;
    api("/api/personas", { params: { uid: friend.user_id } })
      .then((p) => {
        if (String(state.currentUid) !== String(friend.user_id)) return;
        const cur = p.active || "";
        $("#chat-sub").textContent = `QQ ${friend.user_id} · 角色 ${personaName(cur)} · 输入会以她的身份发出`;
      })
      .catch(() => {});
    loadThread();
    loadMemo();
  }

  async function loadThread() {
    if (!state.currentUid) return;
    try {
      const data = await api("/api/messages", { params: { user_id: state.currentUid, limit: 80 } });
      const messages = data.messages || [];
      const thread = $("#thread");
      if (!messages.length) {
        thread.innerHTML = `<div class="empty">还没有聊天记录</div>`;
        return;
      }
      state.lastMessageId = messages[messages.length - 1].id || 0;
      thread.innerHTML = messages.map(renderBubble).join("");
      thread.scrollTop = thread.scrollHeight;
    } catch (err) {
      toast(`聊天记录加载失败：${err.message}`, true);
    }
  }

  function renderBubble(m) {
    const out = m.direction === "out";
    const text = messageText(m);
    const filter = $("#msg-filter")?.value?.trim();
    if (filter && !text.includes(filter)) return "";
    return `<div class="bubble-row ${out ? "out" : "in"}">
      <div class="bubble">${esc(text)}</div>
      <span class="bubble-time">${fmtTime(m.time)}</span>
    </div>`;
  }

  async function sendMessage() {
    const box = $("#composer");
    const text = box.value.trim();
    if (!text || !state.currentUid) return;
    const btn = $("#send");
    btn.disabled = true;
    try {
      await api("/api/send/text", {
        method: "POST",
        body: { target: { type: "private", id: Number(state.currentUid) }, text },
      });
      box.value = "";
      toast("已以她的身份发出");
      await loadThread();
    } catch (err) {
      toast(`发送失败：${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  }

  /* ---------------- 心智 ---------------- */
  async function loadMind() {
    // 各块独立加载：任何一块失败都不该让整页空白
    const [mindR, traitsR, eventsR, memoriesR, relationsR] = await Promise.allSettled([
      api("/api/mind"),
      api("/api/traits"),
      api("/api/memory/events", { params: { limit: 12 } }),
      api("/api/memory", { params: { limit: 200 } }),
      api("/api/relationships"),
    ]);
    const failed = [];
    if (!state.friends || !state.friends.length) {
      try {
        const list = await api("/api/friends");
        state.friends = (Array.isArray(list) ? list : list.friends || []).filter(
          (f) => String(f.user_id) !== String(state.selfId || "")
        );
      } catch (_) {
        state.friends = [];
      }
    }
    if (mindR.status === "fulfilled") {
      const mood = (mindR.value.mood) || {};
      setRing("#ring-valence", mood.valence, "var(--accent)");
      setRing("#ring-arousal", mood.arousal, "var(--accent-3)");
      setRing("#ring-energy", mood.energy, "var(--accent-2)");
    } else failed.push("心情");
    if (traitsR.status === "fulfilled") renderTraitList(traitsR.value);
    else failed.push("性格");
    if (relationsR.status === "fulfilled") renderRelations(relationsR.value);
    else failed.push("关系");
    if (memoriesR.status === "fulfilled") renderMemories((memoriesR.value.memories) || []);
    else failed.push("长期记忆");
    if (eventsR.status === "fulfilled") renderEvents((eventsR.value.events) || []);
    else failed.push("情节记忆");
    try { await loadMemo(); } catch (_) { failed.push("当天备忘"); }
    if (failed.length) toast(`这些块没加载出来：${failed.join("、")}`, true);
  }

  function renderRelations(data) {
    const items = (data && data.items) || [];
    $("#relation-list").innerHTML = items
      .map((r) => {
        const warm = Math.max(0, Math.min(100, r.warmth));
        const tension = Math.max(0, Math.min(100, r.tension));
        const stage = r.stage || "—";
        const cls = ["亲近", "黏人"].includes(stage) ? "hot" : ["生分", "冷战"].includes(stage) ? "cold" : "";
        const ev = (r.events || [])[0];
        return `<div class="rel-item">
          <b>${esc(r.name || r.uid)}</b>
          <div class="rel-bars">
            <div class="rel-bar warm"><span>温度</span><div class="bar"><i style="width:${warm}%"></i></div><span>${warm.toFixed(0)}</span></div>
            <div class="rel-bar tension"><span>张力</span><div class="bar"><i style="width:${tension}%"></i></div><span>${tension.toFixed(0)}</span></div>
          </div>
          <div style="text-align:right">
            <span class="rel-stage ${cls}">${esc(stage)}</span>
            ${ev ? `<div class="hint" style="margin-top:6px">${esc(String(ev.reason || "").slice(0, 18))}</div>` : ""}
          </div>
        </div>`;
      })
      .join("") || `<div class="hint">还没有关系数据。</div>`;
  }

  function renderTraitList(traits) {
    const now = traits.now || {};
    const marks = traits.marks || [];
    $("#trait-rows").innerHTML = Object.entries(TRAIT_LABELS)
      .map(([key, label]) => {
        const v = pct((now[key] ?? 50) / 100);
        return `<div class="mood-row"><b>${label}</b><div class="bar"><i style="width:${v * 100}%"></i></div><span>${Math.round(now[key] ?? 50)}</span></div>`;
      })
      .join("");
    const tail = marks
      .slice(-4)
      .map((m) => `<div class="event"><b>${esc(m.note || m.source || "年轮")}</b> · ${fmtDays(m.at)}</div>`)
      .join("");
    $("#trait-narrative").innerHTML =
      (traits.narrative ? `<p class="mood-note">${esc(traits.narrative)}</p>` : `<p class="mood-note">还没有写下自我叙事。</p>`) + tail;
  }

  function setRing(selector, value, color) {
    const el = $(selector);
    const v = pct(value);
    el.style.background = `conic-gradient(${color} ${v * 360}deg, rgba(255,255,255,.06) 0deg)`;
    el.querySelector("span").textContent = v.toFixed(2);
  }

  async function loadMemo() {
    const sel = document.querySelector('#memo-friend');
    if (sel && state.friends && state.friends.length) {
      const opts = state.friends
        .map((f) => `<option value="${f.user_id}">${f.remark || f.nickname || f.user_id}</option>`)
        .join('');
      if (sel.dataset.ready !== String(state.friends.length)) {
        sel.innerHTML = opts;
        sel.dataset.ready = String(state.friends.length);
      }
    }
    const uid = state.memoUid || state.currentUid || (state.friends[0] && state.friends[0].user_id);
    if (sel && uid) sel.value = String(uid);
    if (!uid) {
      $("#memo").textContent = "先选一个好友";
      return;
    }
    try {
      const data = await api("/api/memory/memo", { params: { uid, persona: state.persona || undefined } });
      const memo = data.memo || {};
      const label = personaName(data.persona || state.persona);
      $("#memo-date").textContent = memo.updated_at
        ? `${label} · ${fmtDays(memo.updated_at)} · ${memo.msg_count || 0} 条消息压缩`
        : `${label} · 今天还没有压缩`;
      $("#memo").textContent =
        memo.memo || `当前角色（${label}）今天还没有和这个人的备忘。`;
    } catch (err) {
      $("#memo").textContent = `读取失败：${err.message}`;
    }
  }

  let memoryCache = [];
  function renderMemories(items) {
    memoryCache = items;
    paintMemories();
  }

  function paintMemories() {
    const filter = $("#mem-filter")?.value?.trim() || "";
    const items = memoryCache.filter((m) => !filter || (m.content || "").includes(filter));
    $("#mem-list").innerHTML = items
      .slice(0, 120)
      .map((m) => `<div class="mem" data-id="${m.id}">
        <span class="kind">${esc(m.kind || "fact")}</span>
        <span class="txt">${esc(m.content)}</span>
        <button class="btn ghost sm del" data-del="${m.id}">删除</button>
      </div>`)
      .join("") || `<div class="empty">没有匹配的记忆</div>`;
  }

  function renderEvents(items) {
    $("#event-list").innerHTML = items
      .map((e) => `<div class="event"><b>${esc(e.summary || "")}</b><br>${esc(e.emotion || "")} · ${fmtDays(e.at)}</div>`)
      .join("") || `<div class="empty">还没有情节记忆</div>`;
  }

  /* ---------------- 控制 ---------------- */
  async function loadControl() {
    try {
      const [brain, proactive, traffic, profile, imagegen, people, friends, initiatives] = await Promise.all([
        api("/api/brain"),
        api("/api/proactive"),
        api("/api/traffic"),
        api("/api/profile"),
        api("/api/imagegen"),
        api("/api/personas"),
        api("/api/friends"),
        api("/api/initiative").catch(() => null),
      ]);
      renderInitiative(initiatives);
      renderPersonas(people, Array.isArray(friends) ? friends : friends.friends || []);
      const toggles = [
        {
          key: "autoreply",
          label: "自动回复",
          desc: "收到好友消息后自动回（关闭后只记录不回）",
          on: !!brain.enabled,
          change: async (next) => api("/api/brain/enabled", { method: "POST", body: { enabled: next } }),
        },
      ];
      $("#toggle-list").innerHTML = toggles
        .map(
          (t) => `<div class="toggle-row">
            <div><div class="label">${t.label}</div><div class="desc">${t.desc}</div></div>
            <button class="switch ${t.on ? "on" : ""}" data-toggle="${t.key}"></button>
          </div>`
        )
        .join("");
      $("#reply-kv").innerHTML = [
        ["模型", brain.model],
        ["防抖间隔", `${brain.gap}s`],
        ["思考时间", brain.think ? `${brain.think.min}~${brain.think.max}s` : "—"],
        ["历史条数", brain.history],
        ["允许范围", brain.allowlist_all_friends ? "所有好友" : (brain.allowlist || []).join(", ") || "白名单"],
        ["并发上限", `${brain.max_concurrency}`],
      ]
        .map(([k, v]) => `<div class="kv"><span>${k}</span><b>${esc(v)}</b></div>`)
        .join("");
      $("#runtime-kv").innerHTML = [
        ["网关", "在线"],
        ["戳一戳", proactive.poke?.enabled ? `开 · 今天 ${proactive.poke.pokes_today}/${proactive.poke.daily_max}` : "关"],
        ["自动说说", proactive.feed?.enabled ? `开 · 今天 ${proactive.feed.feeds_today ?? 0}/${proactive.feed.daily_max}` : "关"],
        ["主动私聊", proactive.message?.enabled ? `开 · 今天 ${proactive.message.sent_today ?? 0}/${proactive.message.daily_max}` : "关"],
        ["生图", imagegen.enabled ? `${imagegen.provider} · ${imagegen.model}` : "关"],
        ["签名", profile.long_nick || "—"],
        ["发送", `共 ${traffic.send?.sent_total ?? 0} 条 · 间隔 ${traffic.send?.spacing ?? "—"}s`],
      ]
        .map(([k, v]) => `<div class="kv"><span>${k}</span><b>${esc(v)}</b></div>`)
        .join("");
      $(".switch[data-toggle='autoreply']")?.addEventListener("click", async (event) => {
        const el = event.currentTarget;
        const next = !el.classList.contains("on");
        try {
          await api("/api/brain/enabled", { method: "POST", body: { enabled: next } });
          el.classList.toggle("on", next);
          toast(next ? "自动回复已打开" : "自动回复已关闭");
        } catch (err) {
          toast(`切换失败：${err.message}`, true);
        }
      });
    } catch (err) {
      toast(`控制面板加载失败：${err.message}`, true);
    }
  }

  const ACTIONS = {
    poke: () => api("/api/proactive/poke", { method: "POST", params: { force: true } }),
    signature: () => api("/api/profile/refresh", { method: "POST", params: { force: true } }),
    "feed-preview": () => api("/api/proactive/feed/preview", { method: "POST" }),
    keeper: () => api("/api/keeper/tick", { method: "POST", params: { force: true } }),
  };

  async function runAction(name) {
    const out = $("#ctrl-output");
    out.textContent = "执行中…";
    try {
      const data = await ACTIONS[name]();
      out.textContent = JSON.stringify(data, null, 2);
      toast("完成");
    } catch (err) {
      out.textContent = `失败：${err.message}`;
      toast(`失败：${err.message}`, true);
    }
  }

  /* ---------------- 素材 ---------------- */
  async function loadMedia() {
    try {
      const [stickerbook, images, outbox] = await Promise.all([
        api("/api/stickerbook"),
        api("/api/images", { params: { limit: 60 } }),
        api("/api/media/outbox", { params: { limit: 30 } }),
      ]);
      const stickerItems = stickerbook.items || [];
      $("#sticker-count").textContent = `${stickerbook.count ?? stickerItems.length} 个`;
      $("#sticker-gallery").innerHTML = stickerItems
        .map((item) => {
          const file = basename(item.path);
          const cap = item.note || item.tags || item.summary || "";
          return `<div class="tile"><img loading="lazy" src="/media/inbox/${encodeURIComponent(file)}" alt=""><span class="cap">${esc(cap)}</span></div>`;
        })
        .join("") || `<div class="empty">表情包库还空着</div>`;

      const imageItems = images.items || [];
      $("#image-count").textContent = `${imageItems.length} 张`;
      $("#image-gallery").innerHTML = imageItems
        .map((item) => {
          const file = basename(item.path);
          return `<div class="tile"><img loading="lazy" src="/media/inbox/${encodeURIComponent(file)}" alt=""><span class="cap">${esc((item.summary || "").slice(0, 40))}</span></div>`;
        })
        .join("") || `<div class="empty">还没有收到图片</div>`;

      const outItems = outbox.items || [];
      $("#outbox-count").textContent = `${outItems.length} 张`;
      $("#outbox-gallery").innerHTML = outItems
        .map((item) => `<div class="tile"><img loading="lazy" src="/media/outbox/${encodeURIComponent(item.name)}" alt=""><span class="cap">${esc(item.scene || fmtDays(item.at))}</span></div>`)
        .join("") || `<div class="empty">她还没生成过图</div>`;
    } catch (err) {
      toast(`素材加载失败：${err.message}`, true);
    }
  }

  const basename = (path) => String(path || "").split(/[\\/]/).pop();

  /* ---------------- 日记 ---------------- */
  const WEEKDAYS = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];

  const formatDay = (day) => {
    const d = new Date(`${day}T00:00:00`);
    if (Number.isNaN(d.getTime())) return day;
    return `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日 · ${WEEKDAYS[d.getDay()]}`;
  };

  const formatDayShort = (day) => {
    const d = new Date(`${day}T00:00:00`);
    if (Number.isNaN(d.getTime())) return day;
    return `${d.getMonth() + 1} 月 ${d.getDate()} 日 · 周${WEEKDAYS[d.getDay()].slice(-1)}`;
  };

  async function loadDiaryList() {
    try {
      const data = await api("/api/diaries", { params: { limit: 60 } });
      state.diaryDays = data.items || [];
      $("#diary-count").textContent = `${state.diaryDays.length} 篇`;
      $("#diary-days").innerHTML =
        state.diaryDays
          .map(
            (item) => `<div class="diary-day${item.day === state.diaryDay ? " active" : ""}" data-day="${item.day}">
              <b>${esc(formatDayShort(item.day))}</b>
              <small>${esc(item.preview || "……")}</small>
            </div>`
          )
          .join("") || `<div class="empty">还没有写过日记</div>`;
      const target = state.diaryDay || (state.diaryDays[0] && state.diaryDays[0].day);
      if (target) {
        await loadDiary(target);
      } else {
        renderDiary(null);
      }
    } catch (err) {
      toast(`日记列表加载失败：${err.message}`, true);
    }
  }

  async function loadDiary(day) {
    state.diaryDay = day;
    $$(".diary-day").forEach((el) => el.classList.toggle("active", el.dataset.day === day));
    try {
      const data = await api("/api/diary", { params: { day } });
      renderDiary(data);
    } catch (err) {
      toast(`日记加载失败：${err.message}`, true);
    }
  }

  function renderDiary(data) {
    const body = $("#diary-body");
    const title = $("#diary-title");
    const meta = $("#diary-meta");
    if (!data || !data.exists) {
      const day = (data && data.day) || state.diaryDay || "";
      title.textContent = day ? formatDay(day) : "她的日记";
      meta.textContent = "还没写";
      body.innerHTML = `<div class="empty">这一天还没有日记。到晚上 23:30 她会自己写；也可以点下面的按钮让她现在写一篇。</div>`;
      return;
    }
    const text = String(data.text || "");
    const lines = text.split("\n");
    const paragraphs = lines
      .filter((line) => line.trim() && !line.startsWith("#"))
      .map((line) => `<p>${esc(line.trim())}</p>`)
      .join("");
    title.textContent = formatDay(data.day);
    meta.textContent = `${text.replace(/\s/g, "").length} 字`;
    body.innerHTML = paragraphs || `<div class="empty">这一天只留下了一个标题。</div>`;
    body.scrollTop = 0;
  }

  function stepDiary(direction) {
    const days = state.diaryDays;
    if (!days.length) return;
    const index = days.findIndex((item) => item.day === state.diaryDay);
    const next = days[index + direction];
    if (next) loadDiary(next.day);
    else toast(direction < 0 ? "这是最早的一篇" : "这是最新的一篇");
  }

  async function writeDiaryNow() {
    const btn = $("#diary-write");
    btn.disabled = true;
    toast("她正在写今天的日记…");
    try {
      await api("/api/memory/nightly", { method: "POST" });
      await loadDiaryList();
      toast("写完了");
    } catch (err) {
      toast(`写日记失败：${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  }

  /* ---------------- 事件流 ---------------- */
  function connectEvents() {
    try {
      const es = new EventSource(`/api/events?token=${encodeURIComponent(state.token)}`);
      es.addEventListener("message", () => {
        if (state.view === "chat") loadThread();
        if (state.view === "dash") loadDash();
      });
      es.onerror = () => {
        setConn(false);
        es.close();
        setTimeout(connectEvents, 8000);
      };
    } catch (_) {
      /* ignore */
    }
  }

  /* ---------------- 启动 ---------------- */
  function bind() {

    $("#memo-friend").addEventListener("change", (e) => {
      state.memoUid = e.target.value;
      loadMemo();
    });
    $("#unlock").addEventListener("click", () => unlock($("#token").value));
    $("#token").addEventListener("keydown", (event) => {
      if (event.key === "Enter") unlock($("#token").value);
    });
    $("#lock").addEventListener("click", lock);
    $("#refresh").addEventListener("click", () => {
      toast("刷新中…");
      switchView(state.view);
    });
    $("#nav").addEventListener("click", (event) => {
      const btn = event.target.closest(".nav-item");
      if (btn) switchView(btn.dataset.view);
    });
    $("#friend-list").addEventListener("click", (event) => {
      const el = event.target.closest(".friend");
      if (!el) return;
      selectFriend({ user_id: Number(el.dataset.uid), nickname: el.dataset.name });
    });
    $("#msg-filter").addEventListener("input", loadThread);
    $("#send").addEventListener("click", sendMessage);
    $("#composer").addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        sendMessage();
      }
    });
    $("#diary-days").addEventListener("click", (event) => {
      const el = event.target.closest(".diary-day");
      if (el) loadDiary(el.dataset.day);
    });
    $("#diary-prev").addEventListener("click", () => stepDiary(1));
    $("#diary-next").addEventListener("click", () => stepDiary(-1));
    $("#diary-write").addEventListener("click", writeDiaryNow);
    $("#mem-filter").addEventListener("input", paintMemories);
    $("#mem-list").addEventListener("click", async (event) => {
      const btn = event.target.closest("[data-del]");
      if (!btn) return;
      const id = btn.dataset.del;
      if (!confirm("确定删掉这条记忆？")) return;
      try {
        await api(`/api/memory/${id}`, { method: "DELETE" });
        memoryCache = memoryCache.filter((m) => String(m.id) !== String(id));
        paintMemories();
        toast("已删除");
      } catch (err) {
        toast(`删除失败：${err.message}`, true);
      }
    });
    $("#view-control").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-act]");
      if (btn) runAction(btn.dataset.act);
    });
    $("#persona-apply").addEventListener("click", async () => {
      const target = $("#persona-target").value;
      const friend = $("#persona-friend").value;
      if (!target) return;
      try {
        const body = { persona: target };
        if (friend) body.uid = Number(friend);
        await api("/api/personas", { method: "POST", body });
        toast(friend ? "已给这个好友换卡" : "已改全局默认");
        loadControl();
        loadDash();
      } catch (err) {
        toast(`换卡失败：${err.message}`, true);
      }
    });
    $("#persona-view").addEventListener("change", (event) => {
      state.persona = event.target.value;
      localStorage.setItem(PERSONA_KEY, state.persona);
      setPersona(personaName(state.persona), state.persona);
      toast(`视图角色：${personaName(state.persona)}`);
      switchView(state.view);
    });
  }

  async function start() {
    connectEvents();
    await loadPersonaOptions();
    switchView("dash");
    setInterval(() => {
      if (state.view === "dash") loadDash();
      if (state.view === "mind") loadMemo();
    }, 30000);
  }

  document.addEventListener("DOMContentLoaded", () => {
    bind();
    const boot =
      new URLSearchParams(location.search).get("token") ||
      (location.hash.startsWith("#token=") ? decodeURIComponent(location.hash.slice(7)) : "");
    if (boot) {
      history.replaceState(null, "", location.pathname);
      unlock(boot);
      return;
    }
    if (state.token) {
      unlock(state.token);
    } else {
      $("#token").focus();
    }
  });
})();
