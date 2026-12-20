/*
 * Live wiring: connects the existing AgentArena page UI to the backend API.
 *
 * Strategy: do not rewrite the page. Bootstrap a real workspace + channel
 * through the API, render real channels/messages/tasks/agents/files into the
 * existing DOM, and replace the mock send/create handlers with API calls.
 * If the backend is unreachable, the page keeps its demo content and shows a
 * clear offline banner instead of pretending to be connected.
 */
(function () {
  'use strict';

  var API = window.AgentArenaAPI;
  if (!API) return;

  var state = {
    online: false,
    workspace: null,
    me: null,               // { user_id, display_name }
    membersById: {},        // user_id -> display name
    channels: [],           // ConversationOut[]
    conversations: [],      // DMs/groups
    activeChannelId: null,
    agents: [],             // AgentOut[]
    agentBySystemUser: {},  // system_user_id -> agent
    messages: [],           // MessageOut[]
    agentRuns: {},           // run_id -> { agent_id, status } (active thinking rows)
    swarms: {},              // swarm_run_id -> { goal, agentIds, steps, activities, status }
    ws: null,
    wsRetry: 0,
  };

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function toast(msg) {
    if (typeof window.showToast === 'function') { window.showToast(msg); return; }
    var t = $('toast');
    if (!t) return;
    t.textContent = msg;
    t.classList.add('show');
    setTimeout(function () { t.classList.remove('show'); }, 2600);
  }
  function esc(s) { return (s === null || s === undefined) ? '' : String(s); }

  // ---- Message text rendering ----
  // Agent answers are markdown-ish text with ``` code fences. Prose is set as
  // plain text (never as HTML from the model), and a fence becomes a real
  // code block with its own box, language label and Copy button.
  function renderRichText(mount, text) {
    if (!mount) return;
    mount.innerHTML = '';
    var raw = String(text || '');
    // Tokenize fence markers instead of one big regex: a marker opens or
    // closes a block, wherever it sits (own line, or glued to prose as models
    // often write it). An unclosed fence still renders as code, so a
    // half-streamed answer is readable.
    var marker = /```([^\n`]*)\n?/g;
    var last = 0;
    var match;
    var open = null;
    function addProse(chunk) {
      chunk = chunk.replace(/^\n/, '').replace(/\n$/, '');
      if (!chunk) return;
      var p = document.createElement('div');
      p.className = 'rt-prose';
      inlineRich(p, chunk);
      mount.appendChild(p);
    }
    while ((match = marker.exec(raw)) !== null) {
      if (open) {
        mount.appendChild(codeBlock(open.lang, raw.slice(open.start, match.index)));
        open = null;
      } else {
        addProse(raw.slice(last, match.index));
        open = { lang: match[1], start: marker.lastIndex };
      }
      last = marker.lastIndex;
    }
    if (open) mount.appendChild(codeBlock(open.lang, raw.slice(open.start)));
    else addProse(raw.slice(last));
  }

  function inlineRich(parent, chunk) {
    // Only a small, safe subset: `code` and **bold**. Everything else stays text.
    var re = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;
    var last = 0;
    var m;
    while ((m = re.exec(chunk)) !== null) {
      if (m.index > last) parent.appendChild(document.createTextNode(chunk.slice(last, m.index)));
      var piece = m[0];
      if (piece.charAt(0) === '`') {
        parent.appendChild(el('code', 'rt-inline-code', piece.slice(1, -1)));
      } else {
        parent.appendChild(el('strong', '', piece.slice(2, -2)));
      }
      last = re.lastIndex;
    }
    if (last < chunk.length) parent.appendChild(document.createTextNode(chunk.slice(last)));
  }

  function codeBlock(lang, code) {
    var box = document.createElement('div');
    box.className = 'code-block';
    var head = document.createElement('div');
    head.className = 'code-block-head';
    var label = el('span', 'code-block-lang', String(lang || '').trim().split(/\s+/)[0] || 'code');
    var copy = el('button', 'code-block-copy', 'Copy');
    copy.type = 'button';
    copy.addEventListener('click', function () {
      var done = function () {
        copy.textContent = 'Copied';
        setTimeout(function () { copy.textContent = 'Copy'; }, 1400);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(code).then(done, done);
      } else {
        var area = document.createElement('textarea');
        area.value = code;
        document.body.appendChild(area);
        area.select();
        try { document.execCommand('copy'); } catch (e) {}
        area.remove();
        done();
      }
    });
    head.appendChild(label);
    head.appendChild(copy);
    var pre = document.createElement('pre');
    pre.className = 'code-block-pre';
    var codeEl = document.createElement('code');
    codeEl.textContent = code.replace(/\n$/, '');
    pre.appendChild(codeEl);
    box.appendChild(head);
    box.appendChild(pre);
    return box;
  }
  function initials(name) {
    name = (name || '?').trim();
    var parts = name.split(/\s+/).filter(Boolean);
    return parts.map(function (p) { return p[0]; }).join('').slice(0, 2).toUpperCase() || '?';
  }
  // The character artwork chosen when the agent was created (app.js owns the
  // character list and the image files under assets/characters).
  function characterImg(agent) {
    var chars = window.AgentArenaCharacters;
    if (!agent || !agent.character || !chars) return null;
    for (var i = 0; i < chars.length; i++) {
      if (chars[i].name === agent.character) return chars[i].img || null;
    }
    return null;
  }
  function agentAvatarHtml(agent) {
    var img = characterImg(agent);
    return img ? '<img class="agent-avatar-img" src="' + img + '" alt="">' : initials(agent.name);
  }
  function fmtTime(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    var h = d.getHours(), m = d.getMinutes();
    var ap = h >= 12 ? 'PM' : 'AM';
    h = h % 12 || 12;
    return h + ':' + (m < 10 ? '0' : '') + m + ' ' + ap;
  }
  function fmtWhen(ts) {
    var day = 86400000, diff = Date.now() - ts;
    if (diff < 60000) return 'Just now';
    if (diff < 3600000) return Math.floor(diff / 60000) + ' min ago';
    if (diff < day) return Math.floor(diff / 3600000) + ' h ago';
    if (diff < 7 * day) return Math.floor(diff / day) + ' d ago';
    var d = new Date(ts);
    var months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    var h = d.getHours() % 12 || 12;
    return months[d.getMonth()] + ' ' + d.getDate() + ', ' + h + ':' + (d.getMinutes() < 10 ? '0' : '') + d.getMinutes() + ' ' + (d.getHours() >= 12 ? 'PM' : 'AM');
  }
  function fileKindOf(name) {
    var n = (name || '').toLowerCase();
    if (/\.(xlsx|xls|csv)$/.test(n)) return 'sheet';
    if (/\.(docx|doc|txt|md|odt)$/.test(n)) return 'doc';
    if (/\.pdf$/.test(n)) return 'pdf';
    if (/\.(png|jpe?g|gif|svg|webp)$/.test(n)) return 'img';
    if (/\.(zip|tar|gz|rar)$/.test(n)) return 'zip';
    if (/\.(mp4|mov|mp3|wav)$/.test(n)) return 'media';
    if (/\.(js|ts|json|html|css|py|java)$/.test(n)) return 'code';
    return 'other';
  }
  function fileThumbIcon(kind) {
    var paths = {
      sheet: '<path d="M5 4h14v16H5z"/><path d="M5 10h14M5 15h14M10 10v10M15 10v10"/>',
      doc: '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h5M10 16h5"/>',
      pdf: '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4"/><text x="12" y="16" text-anchor="middle" font-size="5.5" font-weight="700" fill="#fff" stroke="none">PDF</text>',
      img: '<rect x="4" y="5" width="16" height="14" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m4.5 17 4.5-4 3.5 3 3-2.5 4 3.5"/>',
      zip: '<path d="M7 3h10v18H7z"/><path d="M12 3v3M12 8v3M12 13v3"/>',
      media: '<circle cx="12" cy="12" r="8"/><path d="m10 9 5 3-5 3z"/>',
      code: '<path d="m8 8-4 4 4 4M16 8l4 4-4 4"/>'
    };
    return '<span class="file-thumb-icon k-' + kind + '"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + (paths[kind] || '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4"/>') + '</svg></span>';
  }
  function fmtSize(bytes) {
    bytes = Number(bytes || 0);
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  }
  function displayName(userId) {
    if (state.agentBySystemUser[userId]) return state.agentBySystemUser[userId].name;
    return state.membersById[userId] || 'Member';
  }
  function isAgentUser(userId) { return !!state.agentBySystemUser[userId]; }

  function setOfflineBanner(message) {
    var banner = $('backendBanner');
    if (!banner) return;
    banner.hidden = false;
    banner.textContent = message;
  }
  function hideBanner() { var b = $('backendBanner'); if (b) b.hidden = true; }

  function ensureBanner() {
    if ($('backendBanner')) return;
    var banner = document.createElement('div');
    banner.id = 'backendBanner';
    banner.hidden = true;
    banner.setAttribute('role', 'status');
    banner.style.cssText = 'position:fixed;left:50%;transform:translateX(-50%);bottom:18px;z-index:9999;' +
      'background:#3b2f1d;color:#ffd9a0;border:1px solid #8a6a2f;border-radius:10px;padding:10px 14px;' +
      'font-size:13px;max-width:min(640px,92vw);box-shadow:0 10px 30px rgba(0,0,0,.25)';
    document.body.appendChild(banner);
  }

  // ---------------- workspace bootstrap ----------------

  function currentUserFromMembers(members, ws) {
    // AUTH_MODE=disabled dev user is usually the workspace owner.
    var owner = members.filter(function (m) { return m.user_id === ws.owner_id; })[0];
    return owner ? owner.user_id : (members[0] ? members[0].user_id : null);
  }

  function applyWorkspace(ws) {
    state.workspace = ws;
    API.setWorkspace(ws.id);
    var nameEl = document.querySelector('.ws-name');
    if (nameEl) nameEl.textContent = ws.name;
    var subEl = document.querySelector('.ws-sub');
    if (subEl) subEl.textContent = 'Owner · ' + (state.members ? state.members.length : 0) + ' members';
    var av = document.querySelector('.ws-avatar');
    if (av) av.textContent = (ws.name || 'A').trim().charAt(0).toUpperCase();
    document.title = ws.name + ' | AgentCrew';
  }

  function loadMembers() {
    return API.listMembers(state.workspace.id).then(function (members) {
      state.members = members;
      state.membersById = {};
      members.forEach(function (m) {
        // MemberOut carries user_id + role only; names come from user records
        // in member list responses when present, else fall back.
        state.membersById[m.user_id] = m.display_name || m.email || ('Member ' + String(m.user_id).slice(0, 4));
      });
      var me = currentUserFromMembers(members, state.workspace);
      state.me = me ? { user_id: me, display_name: state.membersById[me] || 'You' } : null;
      if (state.me) {
        var nameEl = document.querySelector('.user-name');
        if (nameEl) nameEl.textContent = state.me.display_name;
        var avEl = document.querySelector('.user-avatar');
        if (avEl) avEl.textContent = initials(state.me.display_name);
        var headAv = document.getElementById('channelHeadAvatar');
        if (headAv) {
          headAv.textContent = initials(state.me.display_name);
          headAv.title = state.me.display_name;
        }
      }
      applyWorkspace(state.workspace);
      return members;
    });
  }

  function loadChannels() {
    return API.listChannels(state.workspace.id).then(function (channels) {
      state.channels = channels || [];
      renderChannelList();
      return state.channels;
    });
  }

  function loadConversations() {
    return API.listConversations(state.workspace.id).then(function (convs) {
      state.conversations = convs || [];
      renderDmList();
      return state.conversations;
    }).catch(function () { return []; });
  }

  function loadAgents() {
    return API.listAgents(state.workspace.id).then(function (agents) {
      state.agents = agents || [];
      state.agentBySystemUser = {};
      state.agents.forEach(function (a) {
        if (a.system_user_id) state.agentBySystemUser[a.system_user_id] = a;
      });
      renderPinnedAgents();
      renderYourAgentsLive();
      renderMembersAgentsLive();
      populateTaskAgentSelect();
      renderCalendarAgentsLive();
      renderComputerAgentLive();
      return state.agents;
    }).catch(function () { return []; });
  }

  // ---------------- sidebar rendering ----------------

  function sectionBody(index) {
    var sections = document.querySelectorAll('[data-section]');
    if (!sections[index]) return null;
    var body = sections[index].querySelector('.collapse-body');
    if (!body) {
      body = document.createElement('div');
      body.className = 'collapse-body';
      sections[index].appendChild(body);
    }
    return body;
  }

  function renderChannelList() {
    var body = sectionBody(0);
    if (!body) return;
    body.innerHTML = '';
    body.style.display = 'flex';
    body.style.flexDirection = 'column';
    body.style.gap = '2px';
    state.channels.forEach(function (ch) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'side-item' + (ch.id === state.activeChannelId ? ' active' : '');
      btn.style.cssText = 'display:flex;align-items:center;gap:8px;width:100%;text-align:left;background:none;border:0;' +
        'padding:6px 8px;border-radius:8px;cursor:pointer;font:inherit;color:inherit';
      if (ch.id === state.activeChannelId) btn.style.background = 'rgba(124,92,255,.14)';
      var hash = el('span', '', '#');
      hash.style.cssText = 'opacity:.6;width:14px;text-align:center';
      var label = el('span', '', ch.name || 'Unnamed');
      label.style.cssText = 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
      btn.appendChild(hash);
      btn.appendChild(label);
      btn.addEventListener('click', function () { openChannel(ch.id); });
      body.appendChild(btn);
    });
    if (!state.channels.length) {
      body.appendChild(el('div', '', 'No channels yet — create one with + Create.'));
    }
  }

  function renderDmList() {
    var body = sectionBody(1);
    if (!body) return;
    body.innerHTML = '';
    body.style.display = 'flex';
    body.style.flexDirection = 'column';
    body.style.gap = '2px';
    var dms = state.conversations.filter(function (c) { return c.kind === 'dm'; });
    dms.forEach(function (dm) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'side-item';
      btn.style.cssText = 'display:flex;align-items:center;gap:8px;width:100%;text-align:left;background:none;border:0;' +
        'padding:6px 8px;border-radius:8px;cursor:pointer;font:inherit;color:inherit';
      var who = (dm.member_ids || []).filter(function (id) { return !state.me || id !== state.me.user_id; })[0];
      btn.textContent = who ? displayName(who) : (dm.name || 'Direct message');
      btn.addEventListener('click', function () { openConversation(dm.id, dm.name || 'Direct message'); });
      body.appendChild(btn);
    });
    if (!dms.length) body.appendChild(el('div', '', 'No direct messages yet.'));
  }

  function renderPinnedAgents() {
    var row = document.querySelector('.pinned-row');
    if (!row) return;
    Array.prototype.slice.call(row.querySelectorAll('.pinned-agent')).forEach(function (b) {
      if (b.id !== 'pinAgentBtn') b.remove();
    });
    var pinBtn = $('pinAgentBtn');
    state.agents.slice(0, 4).forEach(function (agent) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'pinned-agent';
      var wrap = document.createElement('span');
      wrap.className = 'blob-wrap';
      var blob = document.createElement('span');
      blob.className = 'agent-blob-mini';
      var blobImg = characterImg(agent);
      if (blobImg) {
        blob.innerHTML = '<img class="agent-avatar-img" src="' + blobImg + '" alt="">';
      } else {
        blob.textContent = initials(agent.name);
      }
      blob.style.cssText = 'display:grid;place-items:center;width:44px;height:44px;border-radius:50%;overflow:hidden;' +
        'background:' + (agent.profile_color || '#7c5cff') + '22;border:2px solid ' + (agent.profile_color || '#7c5cff') + ';font-weight:700';
      wrap.appendChild(blob);
      var dot = el('span', 'online-dot');
      wrap.appendChild(dot);
      btn.appendChild(wrap);
      btn.appendChild(el('span', 'pinned-name', agent.name));
      btn.addEventListener('click', function () {
        toast('Agent "' + agent.name + '" — use @' + agent.slug + ' in chat to invoke it');
      });
      row.insertBefore(btn, pinBtn);
    });
  }

  // ---------------- channel / messages ----------------

  function setChannelHeader(name) {
    var h = document.querySelector('.panel-title h1');
    if (h) h.textContent = name;
    var topicEl = $('channelTopic');
    if (topicEl) {
      var tch = state.channels.filter(function (c) { return c.id === state.activeChannelId; })[0];
      topicEl.textContent = (tch && tch.description) ? tch.description : 'Everyone in the workspace.';
      topicEl.style.display = '';
    }
    var hero = document.querySelector('.channel-hero');
    if (hero) {
      var heroTitle = hero.querySelector('h2');
      var heroText = hero.querySelector('p');
      if (heroTitle) heroTitle.textContent = '#' + name;
      if (heroText) {
        heroText.innerHTML = '';
        heroText.appendChild(document.createTextNode('This is the beginning of the '));
        var strong = document.createElement('strong');
        strong.textContent = name;
        heroText.appendChild(strong);
        heroText.appendChild(document.createTextNode(' channel.'));
      }
    }
    var composer = $('msgInput');
    if (composer) composer.placeholder = 'Message ' + name;
  }

  var openPreview = { att: null, width: 520, boardWidth: 760, threadWidth: 460, fileCustom: false, boardCustom: false, threadCustom: false };

  function fmtBytes(n) {
    if (typeof n !== 'number' || !n) return '';
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }

  function attIconInfo(att) {
    var fname = att.filename || att.name || '';
    var kind = att.kind || '';
    if (kind === 'xlsx' || /\.xlsx$/i.test(fname)) return { label: 'XL', cls: '' };
    if (kind === 'pptx' || /\.pptx?$/i.test(fname)) return { label: 'PPT', cls: 'ppt-icon' };
    if (kind === 'schema') return { label: 'SCHEMA', cls: 'schema-icon' };
    if (kind === 'wireframe') return { label: 'WIRE', cls: 'wire-icon' };
    if (kind === 'flowchart' || /\.svg$/i.test(fname)) return { label: 'FLOW', cls: 'flow-icon' };
    if (kind === 'sql' || /\.sql$/i.test(fname)) return { label: 'SQL', cls: 'sql-icon' };
    if (kind === 'project_brief') return { label: 'BRIEF', cls: 'doc-icon' };
    if (kind === 'document' || /\.docx$/i.test(fname)) return { label: 'DOC', cls: 'doc-icon' };
    if (kind === 'brainstorm') return { label: 'BRAIN', cls: 'brain-icon' };
    if (kind === 'project_plan') return { label: 'PLAN', cls: 'plan-icon' };
    if (kind === 'retro') return { label: 'RETRO', cls: 'retro-icon' };
    if (kind === 'screenshot' || /\.(png|jpe?g)$/i.test(fname)) return { label: 'IMG', cls: 'img-icon' };
    return { label: '⬇', cls: '' };
  }

  function refreshAttachmentButtons() {
    document.querySelectorAll('.msg-attachment[data-att-id]').forEach(function (wrap) {
      var isOpen = openPreview.att && String(wrap.dataset.attId) === String(openPreview.att.id);
      var btn = wrap.querySelector('.msg-attachment-open');
      if (btn) {
        btn.textContent = isOpen ? 'Showing' : 'Open';
        btn.classList.toggle('showing', !!isOpen);
        btn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      }
    });
  }

  // --- The ONE right-side panel: showing a file and showing the live
  // agent board are two contents of the same panel, never two panels.
  function showSidePane(mode) {
    var pane = $('sidePane');
    if (!pane) return;
    var panel = pane.closest('.panel');
    pane.classList.remove('show-file', 'show-board', 'show-thread');
    if (mode) {
      pane.hidden = false;
      pane.classList.add(mode === 'board' ? 'show-board' : (mode === 'thread' ? 'show-thread' : 'show-file'));
      var width = mode === 'board' ? openPreview.boardWidth : (mode === 'thread' ? openPreview.threadWidth : openPreview.width);
      // Pane share of the workspace: a thread is just replies beside the
      // channel, so it takes a third; the sheet/board preview is the main
      // work surface and takes 48%; other inspector views take 67% (the
      // widescreen layout spec). A hand-dragged width still wins, and the
      // chat never goes below 320px.
      var panelWidth = panel ? panel.clientWidth : window.innerWidth;
      var share = mode === 'board' ? 0.48 : (mode === 'thread' ? 0.43 : 0.67);
      var custom = mode === 'board' ? openPreview.boardCustom : (mode === 'thread' ? openPreview.threadCustom : openPreview.fileCustom);
      var desired = custom ? width : Math.round(panelWidth * share);
      var cap = Math.max(260, panelWidth - 320);
      pane.style.flexBasis = Math.min(desired, cap) + 'px';
      if (panel) panel.classList.add('side-split');
    } else {
      pane.hidden = true;
      if (panel) panel.classList.remove('side-split');
    }
    if (mode !== 'thread') {
      var paneEl = $('messagesPane');
      if (paneEl) paneEl.classList.remove('thread-open');
    }
  }

  function closeFilePreview() {
    showSidePane(null);
    openPreview.att = null;
    refreshAttachmentButtons();
  }

  function openFilePreview(att) {
    if (!att || !att.id || !state.workspace) return;
    if (openPreview.att && String(openPreview.att.id) === String(att.id)) {
      closeFilePreview();
      return;
    }
    var pane = $('filePreviewPane');
    var panel = pane ? pane.closest('.panel') : null;
    if (!pane || !panel) return;
    openPreview.att = att;
    showSidePane('file');
    var nameEl = $('filePreviewName');
    if (nameEl) nameEl.textContent = att.filename || att.name || 'file';
    var iconEl = $('filePreviewIcon');
    if (iconEl) {
      var info = attIconInfo(att);
      iconEl.textContent = info.label;
      iconEl.classList.remove('ppt-icon', 'flow-icon', 'wire-icon', 'schema-icon',
                              'sql-icon', 'doc-icon', 'brain-icon', 'plan-icon', 'retro-icon');
      if (info.cls) iconEl.classList.add(info.cls);
    }
    var subEl = $('filePreviewSub');
    if (subEl) {
      var ext = ((att.filename || att.name || '').split('.').pop() || '').toUpperCase();
      subEl.textContent = ext + (att.size ? ' · ' + fmtBytes(att.size) : '');
    }
    var bodyEl = $('filePreviewBody');
    if (bodyEl) bodyEl.innerHTML = '<div class="file-preview-loading">Loading preview…</div>';
    var metaEl = $('filePreviewMeta');
    if (metaEl) metaEl.textContent = '';
    refreshAttachmentButtons();

    var token = API.getToken ? API.getToken() : null;
    fetch(API.base + '/workspaces/' + state.workspace.id + '/agent-files/' + att.id + '/preview',
      { headers: token ? { Authorization: 'Bearer ' + token } : {} })
      .then(function (resp) {
        if (!resp.ok) throw new Error('Preview failed (' + resp.status + ')');
        return resp.json();
      })
      .then(function (data) {
        if (!openPreview.att || String(openPreview.att.id) !== String(att.id)) return;
        renderPreviewData(data);
      })
      .catch(function (err) {
        if (bodyEl && openPreview.att && String(openPreview.att.id) === String(att.id)) {
          bodyEl.innerHTML = '';
          var msg = document.createElement('div');
          msg.className = 'file-preview-empty';
          msg.textContent = 'Could not load preview: ' + err.message;
          bodyEl.appendChild(msg);
        }
      });
  }

  function pptSlideEl(slide, theme, idx, deck) {
    deck = deck || {};
    var slides = deck.slides || [];
    var total = slides.length || 1;
    var n = (idx || 0) + 1;
    var el = document.createElement('div');
    el.className = 'ppt-slide';
    var dark = slide.type === 'title' || slide.type === 'section' || slide.type === 'quote';
    el.style.background = '#' + (dark ? theme.bg : theme.surface);
    el.style.color = '#' + (dark ? theme.on_bg : theme.ink);
    if (dark) el.classList.add('ppt-dark');
    function mk(tag, cls, txt) {
      var d = document.createElement(tag);
      if (cls) d.className = cls;
      if (txt) d.textContent = txt;
      return d;
    }
    // Same footer as the real .pptx: deck title, slide number, progress rule.
    function footer() {
      var f = mk('div', 'ps-foot');
      f.appendChild(mk('span', 'ps-foot-title', (deck.title || '').slice(0, 70)));
      f.appendChild(mk('span', 'ps-foot-num', n + ' / ' + total));
      var track = mk('div', 'ps-progress');
      track.style.background = '#' + (dark ? theme.bg : theme.card);
      var fill = mk('div', 'ps-progress-fill');
      fill.style.width = (100 * n / total) + '%';
      fill.style.background = '#' + theme.accent;
      track.appendChild(fill);
      el.appendChild(f);
      el.appendChild(track);
    }
    if (slide.kicker) {
      var k = mk('div', 'ps-kick', slide.kicker);
      k.style.color = '#' + (dark ? theme.accent2 : theme.accent);
      el.appendChild(k);
    }
    if (slide.type === 'quote') {
      var qm = mk('div', 'ps-quote-mark', '\u201C');
      qm.style.color = '#' + theme.accent;
      el.appendChild(qm);
      var pq = mk('div', 'pq', slide.text || slide.title || '');
      pq.style.color = '#' + theme.on_bg;
      el.appendChild(pq);
      if (slide.attribution) {
        var pa = mk('div', 'pa', '— ' + slide.attribution);
        pa.style.color = '#' + theme.accent2;
        el.appendChild(pa);
      }
      footer();
      return el;
    }
    if (slide.type === 'title' || slide.type === 'section') {
      var blob = mk('div', 'ps-blob');
      blob.style.background = '#' + theme.accent;
      el.appendChild(blob);
      if (slide.type === 'section') {
        var big = mk('div', 'ps-section-num', String(n).padStart(2, '0'));
        big.style.color = '#' + theme.accent2;
        el.appendChild(big);
      }
      if (slide.kicker) {
        var k2 = mk('div', 'ps-kick', slide.kicker);
        k2.style.color = '#' + theme.accent2;
        el.appendChild(k2);
      }
      el.classList.add(slide.type === 'section' ? 'pps-section' : 'pps-title');
      var title = mk('div', 'ps-hero', slide.title || '');
      title.style.color = '#' + theme.on_bg;
      el.appendChild(title);
      var rule = mk('div', 'ps-rule');
      rule.style.background = '#' + theme.accent2;
      el.appendChild(rule);
      if (slide.subtitle) {
        var sub = mk('div', 'ps-sub', slide.subtitle);
        sub.style.color = '#' + theme.on_bg;
        el.appendChild(sub);
      }
      footer();
      return el;
    }
    // Content head, exactly like the .pptx builder: kicker or THEME · NN.
    var kickerText = slide.kicker || ((theme.name || '').toUpperCase() + '  ·  ' + String(n).padStart(2, '0'));
    var kc = mk('div', 'ps-kick', kickerText);
    kc.style.color = '#' + theme.accent;
    el.appendChild(kc);
    if (slide.title) {
      var t = mk('div', 'ps-title', slide.title);
      t.style.color = '#' + theme.ink;
      el.appendChild(t);
    }
    var rule2 = mk('div', 'ps-rule');
    rule2.style.background = '#' + theme.accent;
    el.appendChild(rule2);
    var body = mk('div', 'ps-body');
    el.appendChild(body);
    if (slide.type === 'stats' && slide.stats && slide.stats.length) {
      var sg = mk('div', 'ppt-stats');
      sg.style.gridTemplateColumns = 'repeat(' + slide.stats.length + ',1fr)';
      slide.stats.forEach(function (st) {
        var card = mk('div', 'ppt-stat');
        card.style.background = '#' + theme.card;
        card.style.borderTop = '4px solid #' + theme.accent;
        var v = mk('div', 'pv', st.value || '');
        v.style.color = '#' + theme.accent;
        card.appendChild(v);
        card.appendChild(mk('div', 'pl', st.label || ''));
        sg.appendChild(card);
      });
      body.appendChild(sg);
    } else if (slide.type === 'steps' && slide.steps && slide.steps.length) {
      var sw = mk('div', 'ppt-steps');
      slide.steps.forEach(function (st, i) {
        var cell = mk('div', 'ppt-step');
        var num = mk('div', 'pn', String(i + 1));
        num.style.background = '#' + theme.accent;
        cell.appendChild(num);
        cell.appendChild(mk('div', 'pt2', st.title || ''));
        if (st.detail) cell.appendChild(mk('div', 'pd', st.detail));
        sw.appendChild(cell);
      });
      body.appendChild(sw);
    } else if (slide.type === 'compare' && slide.left) {
      var cmp = mk('div', 'ppt-compare');
      [slide.left, slide.right].forEach(function (side, i) {
        var box = mk('div', 'ppt-side');
        box.style.background = '#' + theme.card;
        box.style.borderTopColor = '#' + (i === 0 ? theme.accent : theme.accent2);
        box.appendChild(mk('div', 'pst', side.title || ('Option ' + (i + 1))));
        var items = (side.items || []).map(function (it) { return '✓  ' + it; }).join('\n');
        var sb = mk('div', 'psi', items);
        sb.style.whiteSpace = 'pre-line';
        box.appendChild(sb);
        cmp.appendChild(box);
      });
      var vs = mk('div', 'ppt-vs', 'VS');
      vs.style.background = '#' + theme.ink;
      cmp.appendChild(vs);
      body.appendChild(cmp);
    } else if (slide.type === 'table' && slide.headers && slide.headers.length) {
      var tbl = document.createElement('table');
      tbl.className = 'ppt-table';
      var thead = document.createElement('thead');
      var htr = document.createElement('tr');
      slide.headers.forEach(function (h) {
        var th = document.createElement('th');
        th.textContent = h;
        th.style.background = '#' + theme.accent;
        th.style.color = '#fff';
        htr.appendChild(th);
      });
      thead.appendChild(htr);
      tbl.appendChild(thead);
      var tbody = document.createElement('tbody');
      (slide.rows || []).forEach(function (row, ri) {
        var tr = document.createElement('tr');
        if (ri % 2 === 1) tr.style.background = '#' + theme.card;
        row.forEach(function (c) {
          var td = document.createElement('td');
          td.textContent = c;
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      body.appendChild(tbl);
    } else if (slide.points && slide.points.length) {
      var np = slide.points.length;
      if (np > 4) {
        // 5-8 points: compact numbered rows, the same layout the built .pptx
        // uses, so a full content slide fits and still reads cleanly.
        var list = mk('div', 'ppt-list');
        // More rows -> tighter rows: the list always fits above the footer.
        list.style.setProperty('--rows', String(np));
        list.style.setProperty('--row-pad', np <= 5 ? '7' : (np <= 6 ? '5' : '3'));
        slide.points.forEach(function (p, i) {
          var row = mk('div', 'ppt-list-row');
          var num = mk('span', 'pln', String(i + 1));
          num.style.background = '#' + theme.accent;
          row.appendChild(num);
          var lb = mk('div', 'plb');
          lb.appendChild(mk('div', 'plh', p.headline || ''));
          if (p.detail) lb.appendChild(mk('div', 'pld', p.detail));
          row.appendChild(lb);
          if (p.metric) {
            var met = mk('span', 'plm', p.metric);
            met.style.color = '#' + theme.accent;
            row.appendChild(met);
          }
          list.appendChild(row);
        });
        body.appendChild(list);
      } else {
        var grid = mk('div', 'ppt-cards');
        grid.style.gridTemplateColumns = np <= 2 ? '1fr' : '1fr 1fr';
        slide.points.forEach(function (p) {
          var card = mk('div', 'ppt-card');
          card.style.background = '#' + theme.card;
          card.style.borderLeftColor = '#' + theme.accent;
          if (p.metric) {
            var m2 = mk('div', 'pc-metric', p.metric);
            m2.style.color = '#' + theme.accent;
            card.appendChild(m2);
          }
          card.appendChild(mk('div', 'pc-head', p.headline || ''));
          if (p.detail) card.appendChild(mk('div', 'pc-detail', p.detail));
          grid.appendChild(card);
        });
        body.appendChild(grid);
      }
    } else if (slide.subtitle) {
      var st3 = mk('div', 'ps-sub', slide.subtitle);
      st3.style.color = '#' + theme.muted;
      body.appendChild(st3);
    }
    footer();
    return el;
  }

  // The file previews below take the element to draw into, so the same
  // renderer serves the right-panel preview and the work board's screen.
  function renderPptxPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody');
    var metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    var slides = data.slides || [];
    var theme = data.theme || {};
    if (!slides.length) {
      var empty = document.createElement('div');
      empty.className = 'file-preview-empty';
      empty.textContent = 'This presentation has no slides.';
      bodyEl.appendChild(empty);
      return;
    }
    if (metaEl) {
      metaEl.textContent = (data.title || 'Presentation') + ' · ' +
        (theme.name || '') + ' theme · ' + slides.length + ' slides';
    }
    var wrap = document.createElement('div');
    wrap.className = 'ppt-preview';
    var thumbs = document.createElement('div');
    thumbs.className = 'ppt-thumbs';
    var main = document.createElement('div');
    main.className = 'ppt-main';
    var stage = document.createElement('div');
    stage.className = 'ppt-stage';
    var nav = document.createElement('div');
    nav.className = 'ppt-nav';
    var info = document.createElement('span');
    info.className = 'pn-info';
    var btns = document.createElement('span');
    btns.className = 'ppt-navbtns';
    var prevBtn = document.createElement('button');
    prevBtn.type = 'button'; prevBtn.className = 'ppt-navbtn'; prevBtn.textContent = '← Prev';
    var nextBtn = document.createElement('button');
    nextBtn.type = 'button'; nextBtn.className = 'ppt-navbtn'; nextBtn.textContent = 'Next →';
    btns.appendChild(prevBtn);
    btns.appendChild(nextBtn);
    nav.appendChild(info);
    nav.appendChild(btns);
    main.appendChild(stage);
    main.appendChild(nav);
    wrap.appendChild(thumbs);
    wrap.appendChild(main);
    bodyEl.appendChild(wrap);

    var current = 0;
    var thumbBtns = [];
    function show(i) {
      current = Math.max(0, Math.min(slides.length - 1, i));
      stage.innerHTML = '';
      stage.appendChild(pptSlideEl(slides[current], theme, current, {title: data.title, slides: slides}));
      thumbBtns.forEach(function (b, bi) { b.classList.toggle('active', bi === current); });
      info.textContent = 'Slide ' + (current + 1) + ' of ' + slides.length;
      prevBtn.disabled = current === 0;
      nextBtn.disabled = current === slides.length - 1;
    }
    slides.forEach(function (s, i) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ppt-thumb';
      btn.title = s.title || ('Slide ' + (i + 1));
      var t = document.createElement('span');
      t.className = 'pt-title';
      t.textContent = s.title || s.text || '';
      t.style.color = (s.type === 'title' || s.type === 'section' || s.type === 'quote')
        ? '#' + theme.on_bg : '#' + theme.ink;
      btn.style.background = '#' + ((s.type === 'title' || s.type === 'section' || s.type === 'quote')
        ? theme.bg : theme.surface);
      var num = document.createElement('span');
      num.className = 'pt-num';
      num.textContent = String(i + 1);
      btn.appendChild(t);
      btn.appendChild(num);
      btn.addEventListener('click', function () { show(i); });
      thumbs.appendChild(btn);
      thumbBtns.push(btn);
    });
    prevBtn.addEventListener('click', function () { show(current - 1); });
    nextBtn.addEventListener('click', function () { show(current + 1); });
    show(0);
  }

  function el(tag, cls, txt) {
    var d = document.createElement(tag);
    if (cls) d.className = cls;
    if (txt !== undefined && txt !== null) d.textContent = txt;
    return d;
  }

  function renderFlowchartPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    if (metaEl) metaEl.textContent = (data.title || 'Flowchart') + ' · ' +
      (data.nodes ? data.nodes.length : 0) + ' steps';
    var wrap = el('div', 'fc-wrap');
    var TYPE_COLORS = { start: '#1e7040', end: '#b03a2e', decision: '#f4a261',
                        process: '#1b9aaa', input: '#9b5de5', output: '#2e9e6b', document: '#8d99ae' };
    var nodes = data.nodes || [], edges = data.edges || [];
    var byId = {};
    nodes.forEach(function (n) { byId[n.id] = n; });
    // Layer by longest path from roots (same idea as backend layout).
    var indeg = {}, succ = {};
    nodes.forEach(function (n) { indeg[n.id] = 0; succ[n.id] = []; });
    edges.forEach(function (e) {
      if (byId[e.to] && byId[e.from]) { indeg[e.to]++; succ[e.from].push(e.to); }
    });
    var depth = {}, queue = [];
    nodes.forEach(function (n) { depth[n.id] = 0; if (!indeg[n.id]) queue.push(n.id); });
    if (!queue.length && nodes.length) queue.push(nodes[0].id);
    var seen = {};
    queue.forEach(function (id) { seen[id] = true; });
    for (var qi = 0; qi < queue.length; qi++) {
      var cur = queue[qi];
      (succ[cur] || []).forEach(function (nx) {
        if (!seen[nx]) { seen[nx] = true; depth[nx] = depth[cur] + 1; queue.push(nx); }
      });
    }
    var layers = {};
    nodes.forEach(function (n) {
      var d = seen[n.id] ? depth[n.id] : 0;
      (layers[d] = layers[d] || []).push(n);
    });
    var layerKeys = Object.keys(layers).map(Number).sort(function (a, b) { return a - b; });
    var pos = {};
    layerKeys.forEach(function (d, di) {
      var row = layers[d];
      var col = el('div', 'fc-row');
      row.forEach(function (n) {
        var card = el('div', 'fc-node fc-' + (n.type || 'process'));
        card.style.borderTopColor = TYPE_COLORS[n.type] || TYPE_COLORS.process;
        card.appendChild(el('div', 'fc-node-label', n.label || ''));
        if (n.detail) card.appendChild(el('div', 'fc-node-detail', n.detail));
        col.appendChild(card);
        pos[n.id] = card;
      });
      wrap.appendChild(col);
      if (di < layerKeys.length - 1) wrap.appendChild(el('div', 'fc-arrow', '↓'));
    });
    // Branch edges shown as a compact legend (keeps the visual clean).
    var branchEdges = edges.filter(function (e) { return e.label; });
    if (branchEdges.length) {
      var list = el('div', 'fc-edges');
      branchEdges.forEach(function (e) {
        var from = byId[e.from], to = byId[e.to];
        list.appendChild(el('div', 'fc-edge',
          (from ? from.label : e.from) + ' → ' + e.label + ' → ' + (to ? to.label : e.to)));
      });
      wrap.appendChild(list);
    }
    bodyEl.appendChild(wrap);
  }

  function renderWireframePreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    if (metaEl) metaEl.textContent = (data.title || 'Wireframe') + ' · ' + (data.device || 'desktop');
    var frame = el('div', 'wf-frame');
    var chrome = el('div', 'wf-chrome');
    chrome.appendChild(el('span', 'wf-dot'));
    chrome.appendChild(el('span', 'wf-url', 'route / page'));
    frame.appendChild(chrome);
    var inner = el('div', 'wf-inner');
    var main = el('div', 'wf-main');
    var side = el('div', 'wf-side');
    var footer = null;
    function wfBlock(b) {
      var block = el('div', 'wf-block wf-' + (b.kind || 'content'));
      if (b.size) block.classList.add('wf-size-' + b.size);
      var kind = b.kind || 'content';
      var detail = (b.detail || '').trim();
      if (kind === 'nav' && detail) {
        var links = detail.split('|').map(function (s) { return s.trim(); }).filter(Boolean);
        if (links.length > 1) {
          block.appendChild(el('div', 'wf-block-label', b.label || ''));
          var navRow = el('div', 'wf-navlinks');
          links.forEach(function (ln) { navRow.appendChild(el('span', 'wf-navlink', ln)); });
          block.appendChild(navRow);
          return block;
        }
      }
      block.appendChild(el('div', 'wf-block-label', b.label || ''));
      if ((kind === 'content' || kind === 'table') && /table\s*:/i.test(detail)) {
        var cols = detail.replace(/.*table\s*:/i, '').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
        if (cols.length) {
          var tbl = document.createElement('table');
          tbl.className = 'wf-table';
          var ht = document.createElement('tr');
          cols.forEach(function (c) { ht.appendChild(el('th', null, c)); });
          var hd = document.createElement('thead'); hd.appendChild(ht); tbl.appendChild(hd);
          var bd = document.createElement('tbody');
          var tr = document.createElement('tr');
          cols.forEach(function () { tr.appendChild(el('td', null, '…')); });
          bd.appendChild(tr); tbl.appendChild(bd);
          block.appendChild(tbl);
          return block;
        }
      }
      if (kind === 'form' && detail) {
        detail.split(/[,+]/).map(function (s) { return s.trim(); }).filter(Boolean).slice(0, 4)
          .forEach(function (f) { block.appendChild(el('div', 'wf-field', f)); });
        return block;
      }
      if ((kind === 'stats' || kind === 'card') && detail) {
        var mets = detail.split(/[,+]/).map(function (s) { return s.trim(); }).filter(Boolean).slice(0, 4);
        if (mets.length > 1) {
          var row = el('div', 'wf-stats');
          mets.forEach(function (m) {
            var cell = el('div', 'wf-stat');
            cell.appendChild(el('div', 'wf-stat-num', '—'));
            cell.appendChild(el('div', 'wf-stat-lab', m));
            row.appendChild(cell);
          });
          block.appendChild(row);
          return block;
        }
      }
      if (kind === 'button' && detail) {
        var btns = detail.split(/\s+(?:\+|and)\s+/).map(function (s) { return s.trim(); }).filter(Boolean).slice(0, 2);
        if (btns.length) {
          var brow = el('div', 'wf-btnrow');
          btns.forEach(function (btn) { brow.appendChild(el('span', 'wf-btn', btn)); });
          block.appendChild(brow);
          return block;
        }
      }
      if (detail) block.appendChild(el('div', 'wf-block-detail', detail));
      return block;
    }
    (data.blocks || []).forEach(function (b) {
      if (b.kind === 'row' && b.children) {
        var rowEl = el('div', 'wf-row');
        b.children.forEach(function (child) { rowEl.appendChild(wfBlock(child)); });
        main.appendChild(rowEl);
      } else if (b.kind === 'sidebar') {
        side.appendChild(wfBlock(b));
      } else if (b.kind === 'footer') {
        footer = wfBlock(b);
      } else {
        main.appendChild(wfBlock(b));
      }
    });
    inner.appendChild(main);
    if (side.children.length) inner.appendChild(side);
    frame.appendChild(inner);
    if (footer) {
      var footWrap = el('div', 'wf-footwrap');
      footWrap.appendChild(footer);
      frame.appendChild(footWrap);
    }
    bodyEl.appendChild(frame);
  }

  function renderSchemaPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    var tables = data.tables || [];
    if (metaEl) metaEl.textContent = (data.title || 'Database Schema') + ' · ' +
      tables.length + ' tables · ' + (data.relationships ? data.relationships.length : 0) + ' relationships';
    var wrap = el('div', 'sch-wrap');
    tables.forEach(function (t) {
      var card = el('div', 'sch-table');
      var head = el('div', 'sch-head', t.name || '');
      card.appendChild(head);
      (t.columns || []).forEach(function (c) {
        var row = el('div', 'sch-col');
        row.appendChild(el('span', null, c.name || ''));
        var right = el('span', 'sch-col-side');
        if (c.pk) right.appendChild(el('span', 'sch-badge pk', 'PK'));
        if (c.fk) right.appendChild(el('span', 'sch-badge fk', 'FK'));
        right.appendChild(el('span', 'sch-col-type', c.type || ''));
        row.appendChild(right);
        card.appendChild(row);
      });
      wrap.appendChild(card);
    });
    var rels = data.relationships || [];
    if (rels.length) {
      var list = el('div', 'sch-rels');
      list.appendChild(el('div', 'sch-rels-title', 'Relationships'));
      rels.forEach(function (r) {
        list.appendChild(el('div', 'sch-rel', r.from + ' → ' + r.to));
      });
      wrap.appendChild(list);
    }
    bodyEl.appendChild(wrap);
  }

  function renderDocPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    if (metaEl) metaEl.textContent = (data.title || 'Document') +
      (data.sections ? ' · ' + data.sections.length + ' sections' : '');
    var doc = el('div', 'doc-page');
    doc.appendChild(el('div', 'doc-title', data.title || 'Document'));
    if (data.subtitle) doc.appendChild(el('div', 'doc-subtitle', data.subtitle));
    if (data.author) doc.appendChild(el('div', 'doc-author', data.author));
    (data.sections || []).forEach(function (s) {
      if (s.heading) doc.appendChild(el('div', 'doc-h', s.heading));
      (s.paragraphs || []).forEach(function (p) { doc.appendChild(el('p', 'doc-p', p)); });
      if (s.bullets && s.bullets.length) {
        var ul = el('ul', 'doc-ul');
        s.bullets.forEach(function (b) { ul.appendChild(el('li', null, b)); });
        doc.appendChild(ul);
      }
      if (s.table && s.table.headers) {
        var tbl = document.createElement('table');
        tbl.className = 'doc-table';
        var thead = document.createElement('thead');
        var htr = document.createElement('tr');
        s.table.headers.forEach(function (h) { htr.appendChild(el('th', null, h)); });
        thead.appendChild(htr); tbl.appendChild(thead);
        var tbody = document.createElement('tbody');
        (s.table.rows || []).forEach(function (r) {
          var tr = document.createElement('tr');
          s.table.headers.forEach(function (_, i) { tr.appendChild(el('td', null, r[i] || '')); });
          tbody.appendChild(tr);
        });
        tbl.appendChild(tbody);
        doc.appendChild(tbl);
      }
    });
    bodyEl.appendChild(doc);
  }

  function renderBrainstormPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    var groups = data.groups || [];
    var total = groups.reduce(function (a, g) { return a + (g.ideas ? g.ideas.length : 0); }, 0);
    if (metaEl) metaEl.textContent = (data.title || 'Brainstorm') + ' · ' +
      groups.length + ' categories · ' + total + ' ideas';
    var wrap = el('div', 'bs-wrap');
    if (data.question) wrap.appendChild(el('div', 'bs-question', data.question));
    groups.forEach(function (g) {
      var col = el('div', 'bs-group');
      var head = el('div', 'bs-group-head', g.name || '');
      head.style.background = '#' + (g.color || '1b9aaa');
      col.appendChild(head);
      (g.ideas || []).forEach(function (idea) {
        var card = el('div', 'bs-idea');
        card.appendChild(el('div', 'bs-idea-title', idea.title || ''));
        if (idea.note) card.appendChild(el('div', 'bs-idea-note', idea.note));
        col.appendChild(card);
      });
      wrap.appendChild(col);
    });
    bodyEl.appendChild(wrap);
  }

  function renderProjectPlanPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    if (metaEl) metaEl.textContent = (data.title || 'Project Plan');
    var wrap = el('div', 'pp-wrap');
    (data.phases || []).forEach(function (p, pi) {
      var phase = el('div', 'pp-phase');
      var head = el('div', 'pp-phase-head');
      head.appendChild(el('span', 'pp-phase-name', p.name || ('Phase ' + (pi + 1))));
      if (p.start || p.end) {
        head.appendChild(el('span', 'pp-phase-dates',
          (p.start || '?') + ' → ' + (p.end || '?')));
      }
      phase.appendChild(head);
      if (p.goal) phase.appendChild(el('div', 'pp-phase-goal', p.goal));
      (p.tasks || []).forEach(function (t) {
        var row = el('div', 'pp-task');
        var left = el('div', 'pp-task-main');
        left.appendChild(el('span', 'pp-task-title', t.title || ''));
        if (t.owner) left.appendChild(el('span', 'pp-task-owner', t.owner));
        row.appendChild(left);
        var right = el('div', 'pp-task-side');
        var dates = (t.start || '') + (t.end ? ' → ' + t.end : '');
        if (dates.trim()) right.appendChild(el('span', 'pp-task-dates', dates));
        if (t.days) right.appendChild(el('span', 'pp-dur', t.days + (t.days === '1' ? ' day' : ' days')));
        if (t.status) right.appendChild(el('span', 'pp-status', t.status));
        row.appendChild(right);
        phase.appendChild(row);
      });
      wrap.appendChild(phase);
    });
    bodyEl.appendChild(wrap);
  }

  function renderRetroPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    if (metaEl) metaEl.textContent = data.title || 'Retrospective';
    var wrap = el('div', 'rt-wrap');
    var colsDef = [
      ['Went well', 'rt-good', data.went_well || []],
      ['To improve', 'rt-mid', data.to_improve || []],
      ['Action items', 'rt-act', data.actions || []],
    ];
    colsDef.forEach(function (cd) {
      var col = el('div', 'rt-col ' + cd[1]);
      col.appendChild(el('div', 'rt-col-head', cd[0]));
      cd[2].forEach(function (it) {
        var card = el('div', 'rt-item');
        card.appendChild(el('div', 'rt-item-text', it.text || ''));
        var owner = it.owner || it.detail || '';
        if (owner) card.appendChild(el('div', 'rt-item-owner', owner));
        col.appendChild(card);
      });
      if (!cd[2].length) col.appendChild(el('div', 'rt-empty', '—'));
      wrap.appendChild(col);
    });
    bodyEl.appendChild(wrap);
  }

  function renderSqlPreview(data, mount) {
    var bodyEl = mount || $('filePreviewBody'), metaEl = mount ? null : $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    if (metaEl) metaEl.textContent = 'SQL schema';
    var pre = el('pre', 'sql-code', data.text || '');
    bodyEl.appendChild(pre);
  }

  function colLetter(i) {
    var s = '';
    var n = i + 1;
    while (n > 0) {
      var rem = (n - 1) % 26;
      s = String.fromCharCode(65 + rem) + s;
      n = Math.floor((n - 1) / 26);
    }
    return s;
  }

  // Empty Excel-like grid for blank sheets: column letters on top,
  // row numbers down the side, empty cells throughout.
  function renderSheetGrid(bodyEl, headersIn, rowsIn, colCountIn, rowCountIn) {
    var headers = headersIn || [];
    var rows = rowsIn || [];
    var colCount = Math.max(colCountIn || 0, headers.length, 8);
    rows.forEach(function (r) { if (r && r.length > colCount) colCount = r.length; });
    var rowCount = Math.max(rowCountIn || 0, rows.length + (headers.length ? 1 : 0), 20);
    var table = document.createElement('table');
    table.className = 'file-preview-table sheet-grid';
    var thead = document.createElement('thead');
    var htr = document.createElement('tr');
    var corner = document.createElement('th');
    corner.className = 'sheet-corner';
    htr.appendChild(corner);
    for (var c = 0; c < colCount; c++) {
      var cth = document.createElement('th');
      cth.className = 'sheet-colhead';
      cth.textContent = colLetter(c);
      htr.appendChild(cth);
    }
    thead.appendChild(htr);
    table.appendChild(thead);
    var tbody = document.createElement('tbody');
    for (var r = 0; r < rowCount; r++) {
      var tr = document.createElement('tr');
      var rn = document.createElement('td');
      rn.className = 'sheet-rowhead';
      rn.textContent = String(r + 1);
      tr.appendChild(rn);
      for (var cc = 0; cc < colCount; cc++) {
        var td = document.createElement('td');
        td.className = 'sheet-cell';
        if (r === 0 && headers.length) {
          td.className += ' sheet-header-cell';
          var hv = headers[cc];
          td.textContent = hv === null || hv === undefined ? '' : String(hv);
        } else {
          var dataRow = headers.length ? r - 1 : r;
          if (dataRow >= 0 && dataRow < rows.length) {
            var v = rows[dataRow] ? rows[dataRow][cc] : null;
            if (typeof v === 'number') td.className += ' num';
            td.textContent = v === null || v === undefined ? '' : String(v);
          }
        }
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    bodyEl.appendChild(table);
  }

  function renderPreviewData(data) {
    if (data && data.kind === 'image' && data.data_url) {
      var bodyEl = $('filePreviewBody');
      var metaEl = $('filePreviewMeta');
      if (bodyEl) {
        bodyEl.innerHTML = '';
        var img = document.createElement('img');
        img.className = 'file-preview-img';
        img.src = data.data_url;
        img.alt = data.filename || 'screenshot';
        img.style.cssText = 'width:100%;height:auto;display:block;border-radius:8px';
        bodyEl.appendChild(img);
      }
      if (metaEl) metaEl.textContent = 'Screenshot from the agent’s computer';
      return;
    }
    if (data && data.kind === 'pptx' && data.slides) {
      renderPptxPreview(data);
      return;
    }
    if (data && data.kind === 'flowchart' && data.nodes) { renderFlowchartPreview(data); return; }
    if (data && data.kind === 'wireframe' && data.blocks) { renderWireframePreview(data); return; }
    if (data && data.kind === 'schema' && data.tables) { renderSchemaPreview(data); return; }
    if (data && (data.kind === 'document' || data.kind === 'project_brief') && data.sections) { renderDocPreview(data); return; }
    if (data && data.kind === 'brainstorm' && data.groups) { renderBrainstormPreview(data); return; }
    if (data && data.kind === 'project_plan' && data.phases) { renderProjectPlanPreview(data); return; }
    if (data && data.kind === 'retro' && (data.went_well || data.actions)) { renderRetroPreview(data); return; }
    if (data && data.kind === 'sql' && typeof data.text === 'string') { renderSqlPreview(data); return; }
    var bodyEl = $('filePreviewBody');
    var metaEl = $('filePreviewMeta');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    var headers = data.headers || [];
    var rows = data.rows || [];
    if (metaEl) {
      var total = typeof data.total_rows === 'number' ? data.total_rows : rows.length;
      metaEl.textContent = (data.sheet ? 'Sheet: ' + data.sheet + ' · ' : '') +
        'Showing ' + rows.length + ' of ' + total + ' rows';
    }
    var headersBlank = headers.every(function (h) {
      return h === null || h === undefined || String(h).trim() === '';
    });
    if (!rows.length && headersBlank) {
      // Blank spreadsheet: draw the empty Excel-like grid (columns + rows).
      // A truly empty sheet can still report one '' header cell, so check
      // every header is blank rather than just the array being empty.
      renderSheetGrid(bodyEl, [], [], 8, 20);
      return;
    }
    var table = document.createElement('table');
    table.className = 'file-preview-table';
    var thead = document.createElement('thead');
    var htr = document.createElement('tr');
    headers.forEach(function (h) {
      var th = document.createElement('th');
      th.textContent = h === null || h === undefined ? '' : String(h);
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    table.appendChild(thead);
    var tbody = document.createElement('tbody');
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      headers.forEach(function (_, idx) {
        var td = document.createElement('td');
        var v = row[idx];
        if (typeof v === 'number') td.className = 'num';
        td.textContent = v === null || v === undefined ? '' : String(v);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    bodyEl.appendChild(table);
  }

  function wireFilePreview() {
    var pane = $('filePreviewPane');
    if (!pane || pane.dataset.wired === '1') return;
    pane.dataset.wired = '1';
    var closeBtn = $('filePreviewCloseBtn');
    if (closeBtn) closeBtn.addEventListener('click', closeFilePreview);
    var dlBtn = $('filePreviewDlBtn');
    if (dlBtn) dlBtn.addEventListener('click', function () {
      if (openPreview.att) downloadAttachment(openPreview.att);
    });
    var copyBtn = $('filePreviewCopyBtn');
    if (copyBtn) copyBtn.addEventListener('click', function () {
      if (!openPreview.att || !state.workspace) return;
      var url = location.origin + API.base + '/workspaces/' + state.workspace.id + '/agent-files/' + openPreview.att.id + '/download';
      function done() { toast('Download link copied'); }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(done).catch(function () { toast(url); });
      } else {
        toast(url);
      }
    });
    // A window shrinking under an open pane must re-clamp it, or the pane
    // would keep its old width and overlap the channel.
    window.addEventListener('resize', function () {
      var pane = $('sidePane');
      if (!pane || pane.hidden) return;
      var mode = pane.classList.contains('show-board') ? 'board' : (pane.classList.contains('show-thread') ? 'thread' : 'file');
      showSidePane(mode);
    });
    var resizer = $('filePreviewResizer');
    if (resizer) {
      resizer.addEventListener('pointerdown', function (ev2) {
        ev2.preventDefault();
        var startX = ev2.clientX;
        var startW = pane.getBoundingClientRect().width;
        function move(ev3) {
          var next = Math.round(startW + (startX - ev3.clientX));
          // Leave the channel at least ~320px: the pane may not cover it.
          var maxW = Math.max(260, Math.round(window.innerWidth - 320));
          next = Math.max(260, Math.min(maxW, next));
          // A dragged width is a deliberate choice: it wins over the
          // 67% / 48% default share from then on.
          if (pane.classList.contains('show-board')) { openPreview.boardWidth = next; openPreview.boardCustom = true; }
          else if (pane.classList.contains('show-thread')) { openPreview.threadWidth = next; openPreview.threadCustom = true; }
          else { openPreview.width = next; openPreview.fileCustom = true; }
          pane.style.flexBasis = next + 'px';
        }
        function up() {
          document.removeEventListener('pointermove', move);
          document.removeEventListener('pointerup', up);
        }
        document.addEventListener('pointermove', move);
        document.addEventListener('pointerup', up);
      });
    }
  }

  function downloadAttachment(att) {
    if (!att || !state.workspace || !att.id) return;
    var url = API.base + '/workspaces/' + state.workspace.id + '/agent-files/' + att.id + '/download';
    var token = API.getToken ? API.getToken() : null;
    fetch(url, { headers: token ? { Authorization: 'Bearer ' + token } : {} })
      .then(function (resp) {
        if (!resp.ok) {
          return resp.json().then(function (j) {
            var m = j && j.error && j.error.message;
            throw new Error(m ? ('Download failed: ' + m) : ('Download failed (' + resp.status + ')'));
          }).catch(function (e2) {
            if (e2 && e2.message && e2.message.indexOf('Download failed') === 0) throw e2;
            throw new Error('Download failed (' + resp.status + ')');
          });
        }
        return resp.blob();
      })
      .then(function (blob) {
        var a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = att.filename || att.name || 'data.xlsx';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(function () { URL.revokeObjectURL(a.href); }, 5000);
      })
      .catch(function (err) {
        if (err && (err.message === 'Failed to fetch' || err.name === 'TypeError')) {
          toast('Could not reach the server — is the backend running on port 8000?');
        } else {
          toast(err.message || 'Download failed');
        }
      });
  }

  // ---- Inline sheet in a chat message -------------------------------------
  // An agent that delivered a spreadsheet shows it right in its message: the
  // real bytes from the preview API, revealed cell by cell with that agent's
  // cursor and name tag. The file is already finished, so the header says
  // "Saved" throughout — the reveal is a rendering of it, not invented work.
  var inlineSheets = {};   // attachment id -> { doc, agent, played }

  function inlineSheetFor(att, agent, mount) {
    var token = API.getToken ? API.getToken() : null;
    fetch(API.base + '/workspaces/' + state.workspace.id + '/agent-files/' + att.id + '/preview',
      { headers: token ? { Authorization: 'Bearer ' + token } : {} })
      .then(function (r) { if (!r.ok) throw new Error('preview ' + r.status); return r.json(); })
      .then(function (doc) {
        if (!doc || (!doc.headers && !doc.rows)) return;
        inlineSheets[att.id] = { doc: doc, agent: agent, played: false };
        drawInlineSheet(inlineSheets[att.id], att, mount);
      })
      .catch(function () { /* the file chip below still works */ });
  }

  function drawInlineSheet(state_, att, mount) {
    var doc = state_.doc, agent = state_.agent;
    var box = document.createElement('div');
    box.className = 'chat-sheet no-drag';
    box.dataset.sheetAtt = att.id;

    var bar = document.createElement('div');
    bar.className = 'chat-sheet-bar';
    var tile = el('span', 'chat-sheet-tile', ((att.filename || 'file').split('.').pop() || 'file').toUpperCase().slice(0, 1));
    var name = el('span', 'chat-sheet-name', att.filename || att.name || 'file');
    var st = el('span', 'chat-sheet-state', 'Saved');
    var chips = document.createElement('span');
    chips.className = 'chat-sheet-chips';
    var color = (agent && agent.profile_color) || '#7c5cff';
    var who = document.createElement('span');
    who.className = 'chat-sheet-chip';
    who.style.background = color + '22';
    who.style.color = color;
    var whoDot = el('i');
    whoDot.style.background = color;
    who.appendChild(whoDot);
    who.appendChild(document.createTextNode((agent && agent.name) || 'agent'));
    chips.appendChild(who);
    bar.appendChild(tile);
    bar.appendChild(name);
    bar.appendChild(st);
    bar.appendChild(chips);
    box.appendChild(bar);

    var fbar = document.createElement('div');
    fbar.className = 'chat-sheet-formula';
    var refEl = el('span', 'chat-sheet-ref', 'A1');
    var fx = el('span', 'chat-sheet-fx', 'fx');
    var valEl = el('span', 'chat-sheet-value', '');
    fbar.appendChild(refEl);
    fbar.appendChild(fx);
    fbar.appendChild(valEl);
    box.appendChild(fbar);

    var grid = document.createElement('div');
    grid.className = 'chat-sheet-grid';
    var headers = doc.headers || [];
    var rows = doc.rows || [];
    var cols = Math.max(headers.length, 1);
    rows.forEach(function (r) { cols = Math.max(cols, (r || []).length); });
    cols = Math.min(cols, 6);
    grid.style.gridTemplateColumns = '24px repeat(' + cols + ',minmax(0,1fr))';
    grid.appendChild(el('div', 'chat-sheet-num', ''));
    for (var c = 0; c < cols; c++) {
      grid.appendChild(el('div', 'chat-sheet-num', String.fromCharCode(65 + c)));
    }
    grid.appendChild(el('div', 'chat-sheet-num', '1'));
    for (var h = 0; h < cols; h++) {
      grid.appendChild(el('div', 'chat-sheet-cell head', headers[h] === undefined ? '' : String(headers[h])));
    }
    var cells = [];
    rows.slice(0, 10).forEach(function (row, ri) {
      grid.appendChild(el('div', 'chat-sheet-num', String(ri + 2)));
      for (var ci = 0; ci < cols; ci++) {
        var v = row && row[ci] !== null && row[ci] !== undefined ? String(row[ci]) : '';
        var cell = el('div', 'chat-sheet-cell', '');
        cell.dataset.value = v;
        grid.appendChild(cell);
        cells.push({ el: cell, r: ri + 2, c: ci });
      }
    });

    var cursor = document.createElement('div');
    cursor.className = 'chat-sheet-cursor';
    cursor.style.color = color;
    cursor.innerHTML = '<svg width="12" height="14" viewBox="0 0 13 15" aria-hidden="true"><path d="M1.5 1.2 1.5 12.6 4.9 9.5 7 13.6 8.9 12.6 6.9 8.7 11.3 8.7Z" fill="currentColor" stroke="#fff" stroke-width="1.1"/></svg>';
    var tag = el('span', 'chat-sheet-tag', (agent && agent.name) || 'agent');
    tag.style.background = color + '22';
    tag.style.color = color;
    cursor.appendChild(tag);
    grid.appendChild(cursor);
    box.appendChild(grid);

    mount.appendChild(box);

    function setRef(cell) {
      refEl.textContent = String.fromCharCode(65 + cell.c) + cell.r;
      valEl.textContent = cell.el.dataset.value || '';
    }
    function moveTo(cell) {
      cell.el.textContent = cell.el.dataset.value || '';
      cell.el.classList.add('written');
      setRef(cell);
      var gr = grid.getBoundingClientRect();
      var cr = cell.el.getBoundingClientRect();
      cursor.style.transition = 'transform .16s ease-out,opacity .12s linear';
      cursor.style.opacity = '1';
      cursor.style.transform = 'translate(' + Math.round(cr.left - gr.left - 2) + 'px,' + Math.round(cr.top - gr.top - 2) + 'px)';
    }
    function reveal() {
      if (!cells.length) return;
      var i = 0;
      moveTo(cells[i++]);
      function step() {
        if (i >= cells.length) return;
        moveTo(cells[i++]);
        setTimeout(step, 45);
      }
      setTimeout(step, 220);
    }
    // Play once per attachment, the first time its message is on screen;
    // afterwards the sheet is simply shown filled.
    if (!state_.played) {
      state_.played = true;
      requestAnimationFrame(reveal);
    } else {
      cells.forEach(function (c) { c.el.textContent = c.el.dataset.value; });
    }
  }

  function messageRow(msg, opts) {
    opts = opts || {};
    var authorName = displayName(msg.author_id);
    var agent = state.agentBySystemUser[msg.author_id];
    var row = document.createElement('div');
    row.className = 'msg-row';
    row.dataset.messageId = msg.id;

    var avatar = document.createElement('div');
    avatar.className = 'user-avatar';
    // A team's final answer is the team's message: it is posted by the lead
    // agent's user, but the whole @everyone turn wrote it.
    var isTeamReply = !!msg.swarm_run_id;
    if (isTeamReply) {
      avatar.textContent = 'T';
      avatar.style.background = '#e8930c33';
    } else if (agent && characterImg(agent)) {
      avatar.innerHTML = '<img class="agent-avatar-img" src="' + characterImg(agent) + '" alt="">';
      avatar.style.background = (agent.profile_color || '#7c5cff') + '22';
    } else {
      avatar.textContent = agent ? initials(agent.name) : initials(authorName);
      if (agent) avatar.style.background = (agent.profile_color || '#7c5cff') + '33';
    }
    row.appendChild(avatar);

    var wrap = document.createElement('div');
    var head = document.createElement('div');
    head.className = 'msg-head';
    var author = document.createElement('span');
    author.className = 'msg-author';
    author.textContent = isTeamReply
      ? 'Team'
      : authorName + (agent ? ' (agent)' : (state.me && msg.author_id === state.me.user_id ? ' (you)' : ''));
    var time = document.createElement('span');
    time.className = 'msg-time';
    time.textContent = fmtTime(msg.created_at);
    head.appendChild(author);
    head.appendChild(time);

    var body = document.createElement('div');
    body.className = 'msg-body';
    renderRichText(body, msg.body);

    // File attachments (e.g. agent-generated .xlsx) — chip with Open /
    // link / download actions, like the reference file header.
    if (msg.attachments && msg.attachments.length) {
      msg.attachments.forEach(function (att) {
        if (!att || !att.id) return;
        // An agent's spreadsheet is shown in the message itself, filled in by
        // its cursor, before the plain file chip.
        var fname = String(att.filename || att.name || '').toLowerCase();
        if (agent && state.workspace && /\.(xlsx|xlsm|csv)$/.test(fname)) {
          var mount = document.createElement('div');
          mount.className = 'chat-sheet-mount';
          body.appendChild(mount);
          var known = inlineSheets[att.id];
          if (known && known.doc) {
            drawInlineSheet(known, att, mount);
          } else {
            inlineSheetFor(att, agent, mount);
          }
        }
        var isShowing = openPreview.att && String(openPreview.att.id) === String(att.id);
        var wrap = document.createElement('div');
        wrap.className = 'msg-attachment no-drag';
        wrap.dataset.attId = att.id;
        wrap.title = att.filename || att.name || 'file';

        var icon = document.createElement('span');
        icon.className = 'msg-attachment-icon';
        var iconInfo = attIconInfo(att);
        icon.textContent = iconInfo.label;
        if (iconInfo.cls) icon.classList.add(iconInfo.cls);
        var label = document.createElement('span');
        label.className = 'msg-attachment-name';
        label.textContent = att.filename || att.name || 'Download file';

        var openBtn = document.createElement('button');
        openBtn.type = 'button';
        openBtn.className = 'msg-attachment-open' + (isShowing ? ' showing' : '');
        openBtn.textContent = isShowing ? 'Showing' : 'Open';
        openBtn.setAttribute('aria-expanded', isShowing ? 'true' : 'false');
        openBtn.title = 'Preview on the right';
        openBtn.addEventListener('click', function (ev2) {
          ev2.stopPropagation();
          openFilePreview(att);
        });

        var linkBtn = document.createElement('button');
        linkBtn.type = 'button';
        linkBtn.className = 'msg-attachment-btn';
        linkBtn.title = 'Copy download link';
        linkBtn.setAttribute('aria-label', 'Copy download link');
        linkBtn.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1.5 1.5"/><path d="M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1.5-1.5"/></svg>';
        linkBtn.addEventListener('click', function (ev2) {
          ev2.stopPropagation();
          if (!state.workspace) return;
          var url = location.origin + API.base + '/workspaces/' + state.workspace.id + '/agent-files/' + att.id + '/download';
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(url).then(function () { toast('Download link copied'); }).catch(function () { toast(url); });
          } else {
            toast(url);
          }
        });

        var dlBtn = document.createElement('button');
        dlBtn.type = 'button';
        dlBtn.className = 'msg-attachment-btn';
        dlBtn.title = 'Download ' + (att.filename || att.name || 'file');
        dlBtn.setAttribute('aria-label', 'Download file');
        dlBtn.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 11l5 5 5-5M4 21h16"/></svg>';
        dlBtn.addEventListener('click', function (ev2) {
          ev2.stopPropagation();
          downloadAttachment(att);
        });

        var actions = document.createElement('span');
        actions.className = 'msg-attachment-actions';
        actions.appendChild(openBtn);
        actions.appendChild(linkBtn);
        actions.appendChild(dlBtn);

        wrap.appendChild(icon);
        wrap.appendChild(label);
        wrap.appendChild(actions);
        body.appendChild(document.createElement('br'));
        body.appendChild(wrap);
      });
    }

    if (msg.pinned_at) {
      var pin = document.createElement('div');
      pin.className = 'msg-pin-note';
      pin.textContent = 'Pinned';
      pin.style.cssText = 'font-size:11px;opacity:.65;margin-top:2px';
      wrap.appendChild(pin);
    }

    wrap.appendChild(head);
    wrap.appendChild(body);
    // Replies to this message live in a thread, not the channel: a count
    // opens them, and the reply action starts one when there are none yet.
    var threadCount = msg.reply_count || (msg.replies ? msg.replies.length : 0);
    if (!opts.inThread) {
      var footer = document.createElement('div');
      footer.className = 'msg-thread-foot';
      var replyBtn = document.createElement('button');
      replyBtn.type = 'button';
      replyBtn.className = 'msg-reply-btn';
      replyBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 17l-5-5 5-5"/><path d="M4 12h11a5 5 0 0 1 5 5v2"/></svg>';
      replyBtn.appendChild(document.createTextNode(threadCount ? threadCount + (threadCount === 1 ? ' reply' : ' replies') : 'Reply'));
      replyBtn.title = threadCount ? 'Open thread' : 'Reply in a thread';
      if (threadCount) replyBtn.classList.add('has-replies');
      replyBtn.addEventListener('click', function (ev2) {
        ev2.stopPropagation();
        openThread(msg);
      });
      footer.appendChild(replyBtn);
      wrap.appendChild(footer);
    }
    row.appendChild(wrap);
    row.tabIndex = 0;
    row.title = 'Double-click to pin/unpin';
    row.addEventListener('dblclick', function () { togglePin(msg); });
    return row;
  }

  function dayLabel(ts) {
    var d = new Date(ts), now = new Date();
    var day = 86400000;
    var startOf = function (x) { return new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime(); };
    var diff = startOf(now) - startOf(d);
    if (diff === 0) return 'TODAY';
    if (diff === day) return 'YESTERDAY';
    var months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return (months[d.getMonth()] + ' ' + d.getDate() + ', ' + d.getFullYear()).toUpperCase();
  }

  // ---- agent "thinking" rows -------------------------------------------
  // While an agent run is queued/running for the open conversation, show a
  // row under the messages: agent avatar + name, animated dots, elapsed
  // time, and a real Stop (POST .../agent-runs/{id}/cancel). Driven by
  // agent_run WS events broadcast from the engine (start + finish).
  var THINKING_MAX_MS = 120000;

  function agentById(id) {
    return (state.agents || []).filter(function (a) { return String(a.id) === String(id); })[0] || null;
  }

  var workBoard = { runId: null, agentId: null, steps: [], started_at: 0, finished: null, computerUrl: null, computerAgentId: null, swarmId: null, team: null, doc: null, docAtt: null, docTimer: null };

  // A team step's prompt is the whole step brief ("Swarm goal: … Your step
  // (1): … Create a synthetic dataset …"). The panel shows only the user's
  // request, never the planner's instructions.
  function swarmGoalText(prompt) {
    var t = String(prompt || '');
    var m = /Swarm goal:\s*([^\n]+)/i.exec(t);
    if (m) return cleanTaskText(m[1]);
    return cleanTaskText(t);
  }

  function agentColor(id) {
    var agent = agentById(id);
    return (agent && agent.profile_color) || '#7c5cff';
  }

  // ---- Computer panel: the document surface -------------------------------
  // Screen mode shows the real file the agent produced (the same bytes the
  // preview API reads), not a step log. The cursor and its name tag move over
  // the real cells, coloured with the agent's own profile colour.
  var computerDoc = { attId: null, doc: null, agent: null, timer: null };

  function computerDocClear() {
    if (computerDoc.timer) { clearTimeout(computerDoc.timer); computerDoc.timer = null; }
    computerDoc.attId = null;
    computerDoc.doc = null;
    computerDoc.agent = null;
    var box = $('computerDoc');
    if (box) box.hidden = true;
    var grid = $('computerDocGrid');
    if (grid) grid.innerHTML = '';
  }

  // Called when a message carrying agent files arrives: the newest file the
  // agent made is what its computer should be showing.
  function noteComputerDoc(msg) {
    if (!msg || !msg.attachments || !msg.attachments.length) return;
    if (!state.agentBySystemUser[msg.author_id]) return;
    var agents = agentById(state.agentBySystemUser[msg.author_id].id);
    for (var i = msg.attachments.length - 1; i >= 0; i--) {
      var att = msg.attachments[i];
      if (att && att.id) {
        showComputerDoc(att, agents);
        return;
      }
    }
  }

  function showComputerDoc(att, agent) {
    if (!att || !att.id || !state.workspace) return;
    if (computerDoc.attId === att.id && computerDoc.doc) { renderComputerDoc(agent); return; }
    computerDoc.attId = att.id;
    computerDoc.agent = agent || null;
    computerDoc.doc = null;
    var nameEl = $('computerDocName');
    var stateEl = $('computerDocState');
    if (nameEl) nameEl.textContent = att.filename || att.name || 'file';
    if (stateEl) stateEl.textContent = 'Opening…';
    var tileEl = $('computerDocTile');
    if (tileEl) tileEl.textContent = ((att.filename || '').split('.').pop() || 'file').toUpperCase().slice(0, 1);
    var token = API.getToken ? API.getToken() : null;
    fetch(API.base + '/workspaces/' + state.workspace.id + '/agent-files/' + att.id + '/preview',
      { headers: token ? { Authorization: 'Bearer ' + token } : {} })
      .then(function (r) { if (!r.ok) throw new Error('preview ' + r.status); return r.json(); })
      .then(function (doc) {
        if (computerDoc.attId !== att.id) return;
        computerDoc.doc = doc || null;
        renderComputerDoc(agent);
        refreshComputerPanel();
      })
      .catch(function () {
        if (computerDoc.attId !== att.id) return;
        if (stateEl) stateEl.textContent = 'Cannot preview this file';
      });
  }

  function renderComputerDoc(agent) {
    var doc = computerDoc.doc;
    var box = $('computerDoc');
    var grid = $('computerDocGrid');
    if (!box || !grid || !doc) return;
    var headers = doc.headers || [];
    var rows = doc.rows || [];
    var stateEl = $('computerDocState');
    var tabsEl = $('computerDocTabs');
    if (!headers.length && !rows.length) { box.hidden = true; return; }
    box.hidden = false;
    if (tabsEl) {
      tabsEl.textContent = '';
      var tab = document.createElement('span');
      tab.className = 'computer-doc-tab active';
      tab.textContent = doc.sheet || 'Sheet1';
      tabsEl.appendChild(tab);
    }
    if (stateEl) stateEl.textContent = 'Saved';
    var cols = Math.max(headers.length, 1);
    rows.forEach(function (r) { cols = Math.max(cols, (r || []).length); });
    cols = Math.min(cols, 8);

    grid.textContent = '';
    grid.style.setProperty('--computer-doc-cols', String(cols));
    // Column letters, then one row of header cells, then the data.
    grid.appendChild(compEl('div', 'computer-doc-corner', ''));
    for (var c = 0; c < cols; c++) {
      grid.appendChild(compEl('div', 'computer-doc-letter', String.fromCharCode(65 + c)));
    }
    grid.appendChild(compEl('div', 'computer-doc-rownum', '1'));
    var headerCells = [];
    for (var h = 0; h < cols; h++) {
      var hc = compEl('div', 'computer-doc-cell head', headers[h] === undefined ? '' : String(headers[h]));
      grid.appendChild(hc);
      headerCells.push(hc);
    }
    var dataCells = [];
    rows.slice(0, 14).forEach(function (row, ri) {
      grid.appendChild(compEl('div', 'computer-doc-rownum', String(ri + 2)));
      for (var ci = 0; ci < cols; ci++) {
        var v = row && row[ci] !== null && row[ci] !== undefined ? String(row[ci]) : '';
        var cell = compEl('div', 'computer-doc-cell', '');
        cell.dataset.value = v;
        grid.appendChild(cell);
        dataCells.push({ el: cell, r: ri + 2, c: ci });
      }
    });

    // The cursor: one tag per agent, in that agent's own colour.
    var color = (agent && agent.profile_color) || '#7c5cff';
    var name = (agent && agent.name) || 'agent';
    var cursor = compEl('div', 'computer-doc-cursor');
    cursor.style.color = color;
    var pin = document.createElement('span');
    pin.className = 'computer-doc-pin';
    pin.innerHTML = '<svg width="12" height="14" viewBox="0 0 13 15" aria-hidden="true"><path d="M1.5 1.2 1.5 12.6 4.9 9.5 7 13.6 8.9 12.6 6.9 8.7 11.3 8.7Z" fill="currentColor" stroke="#fff" stroke-width="1.1"/></svg>';
    var tag = compEl('span', 'computer-doc-tag', name);
    tag.style.background = color + '22';
    tag.style.color = color;
    cursor.appendChild(pin);
    cursor.appendChild(tag);
    grid.appendChild(cursor);

    function placeAt(cell) {
      if (!cell) return;
      var gr = grid.getBoundingClientRect();
      var cr = cell.el.getBoundingClientRect();
      cursor.style.transform = 'translate(' + Math.round(cr.left - gr.left - 2) + 'px,' + Math.round(cr.top - gr.top - 2) + 'px)';
      cursor.style.opacity = '1';
      var refEl = $('computerDocRef');
      if (refEl) refEl.textContent = String.fromCharCode(65 + cell.c) + cell.r;
      var valEl = $('computerDocValue');
      if (valEl) valEl.textContent = cell.el.dataset.value || '';
      cell.el.classList.add('written');
    }

    // The data is already real and complete (the file exists). Revealing it
    // cell by cell is a render of that file, not invented progress; the state
    // line says "Saved" throughout, so nothing claims work that is not done.
    var i = 0;
    placeAt(dataCells[0]);
    function step() {
      if (i >= dataCells.length) { computerDoc.timer = null; return; }
      var cell = dataCells[i++];
      placeAt(cell);
      computerDoc.timer = setTimeout(step, 55);
    }
    if (computerDoc.timer) clearTimeout(computerDoc.timer);
    computerDoc.timer = setTimeout(step, 120);
  }

  function toolStepLabel(tool) {
    var map = {
      browser_navigate: 'Opening a page in its computer',
      browser_read: 'Reading the page',
      browser_click: 'Clicking on its computer',
      browser_type: 'Typing into the page',
      browser_screenshot: 'Taking a screenshot',
      browser_wait: 'Waiting for the page',
      list_tasks: 'Checking workspace tasks',
      create_task: 'Creating a task',
      update_task_status: 'Updating a task',
    };
    return map[tool] || ('Running ' + String(tool || 'a tool').replace(/_/g, ' '));
  }

  function thinkingRow(runId, info) {
    var agent = agentById(info.agent_id);
    var name = info.team ? 'Team' : (agent ? agent.name : 'Agent');
    var row = document.createElement('div');
    row.className = 'msg-row agent-thinking';
    row.dataset.runId = runId;
    row.setAttribute('aria-live', 'polite');

    var avatar = document.createElement('div');
    avatar.className = 'user-avatar';
    if (info.team) {
      avatar.textContent = 'T';
      avatar.style.background = '#e8930c33';
    } else {
      avatar.textContent = initials(name);
      if (agent) avatar.style.background = (agent.profile_color || '#7c5cff') + '33';
    }
    row.appendChild(avatar);

    var card = document.createElement('div');
    card.className = 'agent-working-card';
    var main = document.createElement('div');
    main.className = 'agent-working-main';

    var top = document.createElement('div');
    top.className = 'agent-working-top';
    var nameEl = document.createElement('span');
    nameEl.className = 'agent-working-name';
    nameEl.textContent = name;
    top.appendChild(nameEl);
    var badge = document.createElement('span');
    badge.className = 'agent-working-badge' + (info.status === 'queued' ? ' queued' : '');
    badge.innerHTML = '<i></i>';
    var badgeText = document.createElement('span');
    badgeText.className = 'agent-working-badge-text';
    badgeText.textContent = info.status === 'queued' ? 'Queued' : 'Working';
    badge.appendChild(badgeText);
    top.appendChild(badge);
    var elapsed = document.createElement('span');
    elapsed.className = 'msg-time thinking-elapsed';
    elapsed.textContent = 'just now';
    top.appendChild(elapsed);
    main.appendChild(top);

    var task = document.createElement('div');
    task.className = 'agent-working-task';
    var taskText = document.createElement('span');
    taskText.className = 'working-task-text';
    taskText.textContent = cleanTaskText(info.prompt || '');
    task.appendChild(taskText);
    var suffix = document.createElement('span');
    suffix.className = 'working-task-suffix';
    if (info.team) {
      var last = (info.steps || []).slice(-1)[0];
      suffix.textContent = last && last.agentName
        ? ' · ' + last.agentName + ' is working'
        : ' · Planning how to split the work…';
    } else {
      suffix.textContent = info.status === 'queued' ? ' · Queued…' : ' · Thinking.';
    }
    task.appendChild(suffix);
    var dots = document.createElement('span');
    dots.className = 'thinking-dots';
    dots.setAttribute('aria-hidden', 'true');
    task.appendChild(dots);
    main.appendChild(task);
    card.appendChild(main);

    var actions = document.createElement('div');
    actions.className = 'agent-working-actions';

    var view = document.createElement('button');
    view.type = 'button';
    view.className = 'working-view-btn';
    view.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>';
    var viewLabel = document.createElement('span');
    viewLabel.textContent = 'View';
    view.appendChild(viewLabel);
    view.title = 'See what ' + name + ' is doing';
    view.setAttribute('aria-label', 'View what ' + name + ' is doing');
    view.addEventListener('click', function () {
      openWorkBoard(runId, info);
      refreshViewButtons();
    });
    actions.appendChild(view);

    var stop = document.createElement('button');
    stop.type = 'button';
    stop.className = 'working-stop-btn thinking-stop';
    stop.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';
    var stopLabel = document.createElement('span');
    stopLabel.textContent = 'Stop';
    stop.appendChild(stopLabel);
    stop.title = 'Stop this run';
    stop.setAttribute('aria-label', 'Stop ' + name + ' reply');
    stop.addEventListener('click', function () {
      stopAgentRun(runId, row);
    });
    actions.appendChild(stop);
    card.appendChild(actions);
    row.appendChild(card);
    return row;
  }

  function cleanTaskText(text) {
    var t = String(text || '').trim();
    // The team goal is stored with the planner marker appended; that part is
    // the planner's instruction, not the user's task.
    var marker = t.indexOf('Combine the following agent results');
    if (marker > 0) t = t.slice(0, marker).trim();
    t = t.replace(/@[\w.-]+/g, '').replace(/\s+/g, ' ').trim();
    if (!t) return 'Working on your request';
    if (t.length > 180) t = t.slice(0, 177).trim() + '…';
    return t;
  }

  // Consecutive repeats of the same step (start/stop churn, a loop of the same
  // tool) become one row with a count, so the list stays readable.
  function foldSteps(steps) {
    var out = [];
    (steps || []).forEach(function (s) {
      var last = out[out.length - 1];
      if (last && last.label === s.label && String(last.agentId || '') === String(s.agentId || '')) {
        last.count = (last.count || 1) + 1;
        last.at = s.at || last.at;
      } else {
        out.push(Object.assign({}, s));
      }
    });
    return out;
  }

  function refreshViewButtons() {
    document.querySelectorAll('.agent-thinking').forEach(function (row) {
      var btn = row.querySelector('.working-view-btn');
      if (!btn) return;
      var showing = workBoard.runId && String(workBoard.runId) === String(row.dataset.runId);
      btn.classList.toggle('showing', !!showing);
      var label = btn.querySelector('span');
      if (label) label.textContent = showing ? 'Showing' : 'View';
    });
  }

  function recordWorkStep(runId, tool, when, who) {
    var info = state.agentRuns[runId];
    var step = { tool: tool, label: toolStepLabel(tool), at: when || new Date().toISOString() };
    if (who && who.agentId) {
      step.agentId = who.agentId;
      step.agentName = who.agentName || (agentById(who.agentId) || {}).name || '';
      step.color = who.color || agentColor(who.agentId);
    }
    if (workBoard.runId && String(workBoard.runId) === String(runId)) {
      workBoard.steps.push(step);
      renderWorkBoard(false);
      maybeLoadWorkBoardScreen(info ? info.agent_id : workBoard.agentId);
      return;
    }
    if (info) {
      if (!info.steps) info.steps = [];
      info.steps.push(step);
    }
  }

  // A team step's real work is its tool calls, which arrive as agent_run_activity
  // for that step. The planner's title is only a fallback.
  function swarmStepLabel(data) {
    var t = String(data.title || '').trim();
    if (!t || /final answer/i.test(t)) return 'Working on its part';
    return t.length > 48 ? t.slice(0, 45).trim() + '…' : t;
  }

  // A team step is a step done by ONE agent in the swarm: the board shows
  // that agent's name in its colour (the "named cursor" moving down the list).
  function recordTeamStep(swarmId, data) {
    var swarm = state.swarms[swarmId];
    if (!swarm) return;
    var agentId = data.agent_id;
    var entry = {
      tool: 'team_step',
      label: swarmStepLabel(data),
      agentId: agentId,
      agentName: data.agent_name || (agentById(agentId) || {}).name || '',
      color: data.agent_color || agentColor(agentId),
      at: data.at || new Date().toISOString(),
      taskId: data.task_id,
      runId: data.run_id,
    };
    swarm.steps.push(entry);
    // The swarm's thinking row carries the step so the chat row can say
    // who is doing what right now.
    if (swarm.rowId) {
      var info = state.agentRuns[swarm.rowId];
      if (info) {
        info.steps = swarm.steps.slice();
        info.agent_id = agentId;
        renderThinkingRows();
      }
      if (workBoard.runId && String(workBoard.runId) === String(swarm.rowId)) {
        workBoard.steps = swarm.steps.slice();
        workBoard.agentId = agentId;
        renderWorkBoard(false);
      }
    }
  }

  // Live answer text streamed by the engine (agent_delta): shown under the
  // run's own task line in its thinking row, and as a live reply row on the
  // work board. Each round's text replaces the previous round's.
  function recordAgentDelta(runId, text) {
    if (!runId) return;
    var info = state.agentRuns[runId];
    if (info) {
      info.reply = String(info.reply || '') + String(text || '');
      var row = document.querySelector('.agent-thinking[data-run-id="' + runId + '"]');
      var replyEl = row ? row.querySelector('.working-reply-text') : null;
      if (!replyEl && row) {
        var task = row.querySelector('.agent-working-task');
        if (task) {
          replyEl = document.createElement('div');
          replyEl.className = 'working-reply-text';
          task.parentNode.insertBefore(replyEl, task.nextSibling);
        }
      }
      if (replyEl) renderRichText(replyEl, info.reply);
      var scroller = $('panelScroll');
      if (scroller && row) scroller.scrollTop = scroller.scrollHeight;
    }
    if (workBoard.runId && String(workBoard.runId) === String(runId)) {
      workBoard.reply = String(workBoard.reply || '') + String(text || '');
      renderWorkBoardReply();
    }
  }

  function renderWorkBoardReply() {
    var stepsEl = $('workBoardSteps');
    if (!stepsEl || workBoard.doc) return;
    var replyEl = stepsEl.querySelector('.work-step-reply');
    if (!workBoard.reply) {
      if (replyEl) replyEl.remove();
      return;
    }
    if (!replyEl) {
      replyEl = document.createElement('div');
      replyEl.className = 'work-step work-step-reply current';
      var icon = document.createElement('span');
      icon.className = 'work-step-icon';
      icon.textContent = '✎';
      replyEl.appendChild(icon);
      var body = document.createElement('span');
      body.className = 'work-step-text work-step-reply-text';
      replyEl.appendChild(body);
      stepsEl.appendChild(replyEl);
    }
    renderRichText(replyEl.querySelector('.work-step-reply-text'), workBoard.reply);
    var empty = $('workBoardEmpty');
    if (empty) empty.hidden = true;
    stepsEl.scrollTop = stepsEl.scrollHeight;
  }

  function openWorkBoard(runId, info) {
    info = info || state.agentRuns[runId] || {};
    var agent = agentById(info.agent_id);
    workBoard.runId = runId;
    workBoard.agentId = info.agent_id || null;
    workBoard.prompt = info.prompt || '';
    workBoard.started_at = info.started_at || Date.now();
    workBoard.finished = null;
    workBoard.steps = (info.steps || []).slice();
    workBoard.reply = info.reply || '';
    workBoard.computerUrl = null;
    workBoard.computerAgentId = null;
    workBoard.swarmId = info.swarm_run_id || null;
    workBoard.team = info.team || null;
    workBoard.doc = null;
    workBoard.docAtt = null;
    workBoard.docDrawn = null;
    if (workBoard.docTimer) { clearTimeout(workBoard.docTimer); workBoard.docTimer = null; }
    var labelEl = $('workBoardStepsLabel');
    if (labelEl) labelEl.textContent = 'What it’s doing';
    // The run's own file (already in the chat) is what the board shows.
    var boardAtt = null;
    state.messages.forEach(function (m) {
      if (String(m.author_id) !== String(info.agent_id ? (agentById(info.agent_id) || {}).system_user_id : '')) return;
      (m.attachments || []).forEach(function (a) { if (a && a.id) boardAtt = a; });
    });
    if (boardAtt) workBoardShowDoc(boardAtt, agent);
    // Same single right panel as the file preview: board replaces file.
    openPreview.att = null;
    refreshAttachmentButtons();
    showSidePane('board');
    var nameEl = $('workBoardName');
    if (nameEl) nameEl.textContent = info.team ? 'Team' : (agent ? agent.name : 'Agent');
    renderWorkBoard(false);
    maybeLoadWorkBoardScreen(workBoard.agentId);
  }

  function closeWorkBoard() {
    showSidePane(null);
    workBoard.runId = null;
    refreshViewButtons();
  }

  function renderWorkBoard(keepScreen) {
    var pane = $('sidePane');
    if (!pane || pane.hidden || !workBoard.runId) return;
    var info = state.agentRuns[workBoard.runId] || {};
    var agent = agentById(workBoard.agentId || info.agent_id);
    var sub = $('workBoardSub');
    var dot = $('workBoardDot');
    if (sub) {
      if (workBoard.finished) {
        sub.textContent = workBoard.finished.label;
        sub.className = 'work-board-sub ' + workBoard.finished.cls;
      } else {
        sub.textContent = info.status === 'queued' ? 'Queued…' : 'Working · ' + elapsedLabel(workBoard.started_at || info.started_at);
        sub.className = 'work-board-sub';
      }
    }
    if (dot) {
      dot.className = 'work-board-dot' + (workBoard.finished ? ' ' + workBoard.finished.cls : '');
      dot.style.background = workBoard.team ? '' : (agent ? agentColor(agent.id) : '');
    }
    renderWorkTeam();
    var taskEl = $('workBoardTask');
    if (taskEl) taskEl.textContent = cleanTaskText(workBoard.team ? swarmGoalText(workBoard.prompt || info.prompt) : (info.prompt || workBoard.prompt || ''));
    var stepsEl = $('workBoardSteps');
    if (stepsEl) {
      stepsEl.innerHTML = '';
      // The work board is the agent's screen: when it made a file, the file
      // itself is shown (with its cursor and name tag), not the step log that
      // produced it.
      if (workBoard.doc) {
        // Draw once per file: a live step event re-renders the board, and
        // restarting the slide animation every second would look broken.
        if (workBoard.docDrawn !== String(workBoard.docAtt && workBoard.docAtt.id)) {
          workBoard.docDrawn = String(workBoard.docAtt && workBoard.docAtt.id);
          drawWorkBoardAny(workBoard.doc, agent, stepsEl);
        }
        var stepsLabel = $('workBoardStepsLabel');
        if (stepsLabel) stepsLabel.textContent = 'Screen';
        // The file on the board IS the screen; the separate computer view
        // would just repeat it under a second "Computer screen" label.
        var screenDone = $('workBoardScreen');
        if (screenDone) screenDone.hidden = true;
        var screenLabelDone = $('workBoardScreenLabel');
        if (screenLabelDone) screenLabelDone.hidden = true;
        var emptyDone = $('workBoardEmpty');
        if (emptyDone) emptyDone.hidden = true;
        var stopDone = $('workBoardStop');
        if (stopDone) stopDone.disabled = !!workBoard.finished || !!workBoard.team;
        return;
      }
      var shownSteps = foldSteps(workBoard.steps);
      shownSteps.forEach(function (s, i) {
        var isCurrent = i === shownSteps.length - 1 && !workBoard.finished;
        var row = document.createElement('div');
        row.className = 'work-step' + (String(s.tool || '').indexOf('browser_') === 0 ? ' browser' : '') + (i < shownSteps.length - 1 || workBoard.finished ? ' done' : '') + (isCurrent ? ' current' : '');
        if (s.agentId) {
          row.style.borderLeftColor = s.color || agentColor(s.agentId);
          row.style.borderLeftWidth = '3px';
        }
        var icon = document.createElement('span');
        icon.className = 'work-step-icon';
        icon.textContent = (i < shownSteps.length - 1 || workBoard.finished) ? '✓' : (String(s.tool || '').indexOf('browser_') === 0 ? '◉' : '•');
        if (s.color) icon.style.background = s.color;
        row.appendChild(icon);
        var text = document.createElement('span');
        text.className = 'work-step-text';
        if (s.agentName) {
          var who = document.createElement('span');
          who.className = 'work-step-agent';
          who.textContent = s.agentName;
          who.style.color = s.color || '#39414f';
          text.appendChild(who);
          text.appendChild(document.createTextNode(' · '));
        }
        text.appendChild(document.createTextNode(s.label));
        if (s.count > 1) {
          var count = document.createElement('span');
          count.className = 'work-step-count';
          count.textContent = ' ×' + s.count;
          text.appendChild(count);
        }
        row.appendChild(text);
        if (isCurrent) {
          var cursor = document.createElement('span');
          cursor.className = 'work-step-cursor';
          cursor.style.background = s.color || agentColor(s.agentId);
          row.appendChild(cursor);
        }
        if (s.at) {
          var t = document.createElement('span');
          t.className = 'work-step-time';
          t.textContent = new Date(s.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
          row.appendChild(t);
        }
        stepsEl.appendChild(row);
      });
    }
    var emptyEl = $('workBoardEmpty');
    if (emptyEl) emptyEl.hidden = workBoard.steps.length > 0;
    var stopBtn = $('workBoardStop');
    if (stopBtn) stopBtn.disabled = !!workBoard.finished || !!workBoard.team;
    renderWorkBoardReply();
  }

  // The work board's screen surface: the real file the agent made, drawn cell
  // by cell by the agent's cursor (same rendering as the computer panel). The
  // step log that produced it is not the deliverable, so it is not shown.
  function drawWorkBoardDoc(doc, agent, mount) {
    if (workBoard.docTimer) { clearTimeout(workBoard.docTimer); workBoard.docTimer = null; }
    mount.textContent = '';
    var box = compEl('div', 'computer-doc');
    var bar = compEl('div', 'computer-doc-bar');
    bar.appendChild(compEl('span', 'computer-doc-tile', 'X'));
    bar.appendChild(compEl('span', 'computer-doc-name', workBoard.docAtt ? (workBoard.docAtt.filename || workBoard.docAtt.name || 'file') : 'file'));
    bar.appendChild(compEl('span', 'computer-doc-state', 'Saved'));
    var dots = compEl('span', 'computer-screen-dots');
    dots.innerHTML = '<i></i><i></i><i></i>';
    bar.appendChild(dots);
    box.appendChild(bar);
    var tabs = compEl('div', 'computer-doc-tabs');
    var tab = compEl('span', 'computer-doc-tab active', doc.sheet || 'Sheet1');
    tabs.appendChild(tab);
    box.appendChild(tabs);
    var fbar = compEl('div', 'computer-doc-formula');
    var refEl = compEl('span', 'computer-doc-ref', 'A1');
    fbar.appendChild(refEl);
    fbar.appendChild(compEl('span', 'computer-doc-fx', 'fx'));
    var valEl = compEl('span', 'computer-doc-value', '');
    fbar.appendChild(valEl);
    box.appendChild(fbar);
    var grid = compEl('div', 'computer-doc-grid');
    box.appendChild(grid);
    mount.appendChild(box);

    var headers = doc.headers || [];
    var rows = doc.rows || [];
    var cols = Math.max(headers.length, 1);
    rows.forEach(function (r) { cols = Math.max(cols, (r || []).length); });
    cols = Math.min(cols, 8);
    grid.style.setProperty('--computer-doc-cols', String(cols));
    grid.appendChild(compEl('div', 'computer-doc-corner', ''));
    for (var c = 0; c < cols; c++) grid.appendChild(compEl('div', 'computer-doc-letter', String.fromCharCode(65 + c)));
    grid.appendChild(compEl('div', 'computer-doc-rownum', '1'));
    for (var h = 0; h < cols; h++) {
      grid.appendChild(compEl('div', 'computer-doc-cell head', headers[h] === undefined ? '' : String(headers[h])));
    }
    var cells = [];
    rows.slice(0, 14).forEach(function (row, ri) {
      grid.appendChild(compEl('div', 'computer-doc-rownum', String(ri + 2)));
      for (var ci = 0; ci < cols; ci++) {
        var v = row && row[ci] !== null && row[ci] !== undefined ? String(row[ci]) : '';
        var cell = compEl('div', 'computer-doc-cell', '');
        cell.dataset.value = v;
        grid.appendChild(cell);
        cells.push({ el: cell, r: ri + 2, c: ci });
      }
    });

    var color = (agent && agent.profile_color) || '#7c5cff';
    var name = (agent && agent.name) || 'agent';
    var cursor = compEl('div', 'computer-doc-cursor');
    cursor.style.color = color;
    var pin = compEl('span', 'computer-doc-pin');
    pin.innerHTML = '<svg width="12" height="14" viewBox="0 0 13 15" aria-hidden="true"><path d="M1.5 1.2 1.5 12.6 4.9 9.5 7 13.6 8.9 12.6 6.9 8.7 11.3 8.7Z" fill="currentColor" stroke="#fff" stroke-width="1.1"/></svg>';
    var tag = compEl('span', 'computer-doc-tag', name);
    tag.style.background = color + '22';
    tag.style.color = color;
    cursor.appendChild(pin);
    cursor.appendChild(tag);
    grid.appendChild(cursor);

    function placeAt(cell) {
      if (!cell) return;
      var gr = grid.getBoundingClientRect();
      var cr = cell.el.getBoundingClientRect();
      cursor.style.transition = 'transform .16s ease-out,opacity .12s linear';
      cursor.style.opacity = '1';
      cursor.style.transform = 'translate(' + Math.round(cr.left - gr.left - 2) + 'px,' + Math.round(cr.top - gr.top - 2) + 'px)';
      refEl.textContent = String.fromCharCode(65 + cell.c) + cell.r;
      valEl.textContent = cell.el.dataset.value || '';
      cell.el.textContent = cell.el.dataset.value || '';
      cell.el.classList.add('written');
    }
    // Revealing the real, already-saved values is a render, not progress.
    var i = 0;
    if (!cells.length) return;
    placeAt(cells[i++]);
    function step() {
      if (i >= cells.length) { workBoard.docTimer = null; return; }
      placeAt(cells[i++]);
      workBoard.docTimer = setTimeout(step, 55);
    }
    workBoard.docTimer = setTimeout(step, 120);
  }

  // ---- Work board: the presentation being written ------------------------
  // A .pptx the agent produced is shown as the deck itself: a dark slide the
  // size of the panel, with the agent's cursor and name tag moving to each
  // element while its real text is typed in. The content is the deck's own
  // (already built by the backend) — this only reveals it, slide by slide.
  function drawWorkBoardDeck(doc, agent, mount) {
    if (workBoard.docTimer) { clearTimeout(workBoard.docTimer); workBoard.docTimer = null; }
    mount.textContent = '';
    var slides = doc.slides || [];
    if (!slides.length) return;
    var theme = doc.theme || {};
    var color = (agent && agent.profile_color) || '#7c5cff';
    var agentName = (agent && agent.name) || 'agent';

    var stage = compEl('div', 'board-deck-stage');
    var slideBox = compEl('div', 'board-deck-slide');
    var slideNo = compEl('span', 'board-deck-no', '');
    slideBox.appendChild(slideNo);
    stage.appendChild(slideBox);
    var nav = compEl('div', 'board-deck-nav');
    var navText = compEl('span', 'board-deck-info', '');
    nav.appendChild(navText);
    mount.appendChild(stage);
    mount.appendChild(nav);

    var cursor = compEl('div', 'board-deck-cursor');
    cursor.style.color = color;
    var arrow = compEl('span', 'board-deck-arrow');
    arrow.innerHTML = '<svg width="13" height="15" viewBox="0 0 13 15" aria-hidden="true"><path d="M1.5 1.2 1.5 12.6 4.9 9.5 7 13.6 8.9 12.6 6.9 8.7 11.3 8.7Z" fill="currentColor" stroke="#fff" stroke-width="1.1"/></svg>';
    var tag = compEl('span', 'board-deck-tag', agentName);
    tag.style.background = color + '22';
    tag.style.color = color;
    cursor.appendChild(arrow);
    cursor.appendChild(tag);
    slideBox.appendChild(cursor);

    var timeline = [];
    var idx = 0;

    // Build one slide blank; its text arrives as the cursor reaches it.
    function buildSlide(slide, n, total) {
      slideBox.textContent = '';
      slideBox.appendChild(slideNo);
      slideBox.appendChild(cursor);
      slideNo.textContent = (theme.name || '').toUpperCase() + '  ·  ' + String(n + 1).padStart(2, '0');
      var dark = slide.type === 'title' || slide.type === 'section' || slide.type === 'quote';
      slideBox.style.background = '#' + (dark ? (theme.bg || '0b1220') : (theme.surface || 'ffffff'));
      var pad = compEl('div', 'board-deck-pad');
      slideBox.appendChild(pad);
      navText.textContent = 'Slide ' + (n + 1) + ' of ' + total;
      var items = [];

      if (slide.kicker) {
        var k = compEl('div', 'bds-kick', slide.kicker);
        k.style.color = '#' + (dark ? (theme.accent2 || 'f4d35e') : (theme.accent || '1b9aaa'));
        pad.appendChild(k);
        items.push({ el: k, text: slide.kicker });
      }
      if (slide.type === 'title' || slide.type === 'section') {
        var rule = compEl('div', 'bds-rule');
        rule.style.background = '#' + (theme.accent2 || 'f4d35e');
        pad.appendChild(rule);
        var t = compEl('div', 'bds-title', '');
        t.style.color = '#' + (theme.on_bg || 'ffffff');
        pad.appendChild(t);
        if (slide.title) items.push({ el: t, text: slide.title, typed: true });
        if (slide.subtitle) {
          var sub = compEl('div', 'bds-sub', '');
          sub.style.color = '#' + (theme.on_bg || 'ffffff');
          pad.appendChild(sub);
          items.push({ el: sub, text: slide.subtitle, typed: true });
        }
        return items;
      }
      var head = compEl('div', 'bds-title', '');
      head.style.color = '#' + (dark ? (theme.on_bg || 'fff') : (theme.ink || '12233b'));
      pad.appendChild(head);
      if (slide.title) items.push({ el: head, text: slide.title, typed: true });
      var rule2 = compEl('div', 'bds-rule');
      rule2.style.background = '#' + (theme.accent || '1b9aaa');
      pad.appendChild(rule2);

      if (slide.points && slide.points.length) {
        var list = compEl('div', 'bds-list');
        slide.points.forEach(function (p, i) {
          var row = compEl('div', 'bds-list-row');
          var num = compEl('span', 'bds-num', String(i + 1));
          num.style.background = '#' + (theme.accent || '1b9aaa');
          row.appendChild(num);
          var h = compEl('div', 'bds-point', '');
          h.style.color = '#' + (theme.ink || '12233b');
          row.appendChild(h);
          list.appendChild(row);
          if (p.headline) items.push({ el: h, text: p.headline, typed: true });
        });
        pad.appendChild(list);
      } else if (slide.steps && slide.steps.length) {
        var st = compEl('div', 'bds-list');
        slide.steps.forEach(function (s2, i) {
          var row = compEl('div', 'bds-list-row');
          var num = compEl('span', 'bds-num', String(i + 1));
          num.style.background = '#' + (theme.accent || '1b9aaa');
          row.appendChild(num);
          var h = compEl('div', 'bds-point', '');
          h.style.color = '#' + (theme.ink || '12233b');
          row.appendChild(h);
          st.appendChild(row);
          if (s2.title) items.push({ el: h, text: s2.title, typed: true });
        });
        pad.appendChild(st);
      } else if (slide.stats && slide.stats.length) {
        var stats = compEl('div', 'bds-stats');
        slide.stats.forEach(function (s3) {
          var cell = compEl('div', 'bds-stat');
          var v = compEl('div', 'bds-stat-v', '');
          v.style.color = '#' + (theme.accent || '1b9aaa');
          cell.appendChild(v);
          cell.appendChild(compEl('div', 'bds-stat-l', s3.label || ''));
          stats.appendChild(cell);
          if (s3.value) items.push({ el: v, text: s3.value, typed: true });
        });
        pad.appendChild(stats);
      } else if (slide.text) {
        var q = compEl('div', 'bds-sub', '');
        q.style.color = '#' + (theme.on_bg || 'fff');
        pad.appendChild(q);
        items.push({ el: q, text: slide.text, typed: true });
      }
      return items;
    }

    function moveCursorTo(el) {
      var sr = slideBox.getBoundingClientRect();
      var er = el.getBoundingClientRect();
      cursor.style.transition = 'transform .18s ease-out,opacity .12s linear';
      cursor.style.opacity = '1';
      cursor.style.transform = 'translate(' + Math.round(er.left - sr.left) + 'px,' + Math.round(er.top - sr.top + er.height - 6) + 'px)';
    }

    function typeInto(item, done) {
      var text = item.text;
      moveCursorTo(item.el);
      var i = 0;
      function tick() {
        item.el.textContent = text.slice(0, i);
        i += 1;
        if (i <= text.length) {
          workBoard.docTimer = setTimeout(tick, 14);
        } else {
          item.el.textContent = text;
          workBoard.docTimer = setTimeout(done, 110);
        }
      }
      tick();
    }

    function nextSlide() {
      if (idx >= slides.length) {
        workBoard.docTimer = null;
        cursor.style.opacity = '0';
        return;
      }
      var n = idx++;
      var items = buildSlide(slides[n], n, slides.length);
      cursor.style.opacity = '0';
      var i = 0;
      function nextItem() {
        if (i >= items.length) {
          workBoard.docTimer = setTimeout(nextSlide, 900);
          return;
        }
        var it = items[i++];
        // Untyped elements (rules, numbering) are simply there; only real
        // content is written by the cursor.
        if (it.typed) {
          typeInto(it, nextItem);
        } else {
          nextItem();
        }
      }
      moveCursorTo(slideBox);
      workBoard.docTimer = setTimeout(nextItem, 260);
    }

    nextSlide();
  }

  // ---- Work board: any file the agent made --------------------------------
  // One entry point for every kind the preview API can return: a deck plays
  // as slides, a plain sheet is written cell by cell, and every structured
  // board (flowchart, wireframe, schema, brainstorm, retro, plan, document,
  // SQL, image) is drawn by the same renderer the file preview uses, then
  // revealed by one generic cursor carrying the agent's name.
  var BOARD_STAGE_KINDS = ['flowchart', 'wireframe', 'schema', 'document', 'project_brief',
                           'brainstorm', 'project_plan', 'retro', 'sql', 'image'];
  var BOARD_KIND_LABEL = {
    pptx: 'Slides', xlsx: 'Sheet', flowchart: 'Flowchart', wireframe: 'Wireframe',
    schema: 'Database schema', document: 'Document', project_brief: 'Project brief',
    brainstorm: 'Brainstorm', project_plan: 'Project plan', retro: 'Retro', sql: 'SQL schema',
    image: 'Image'
  };

  function drawWorkBoardAny(doc, agent, mount) {
    if (workBoard.docTimer) { clearTimeout(workBoard.docTimer); workBoard.docTimer = null; }
    if (!doc) return;
    if (doc.kind === 'pptx') { drawWorkBoardDeck(doc, agent, mount); return; }
    if (doc.kind === 'xlsx' || (!doc.kind && (doc.headers || doc.rows))) { drawWorkBoardDoc(doc, agent, mount); return; }
    drawWorkBoardStage(doc, agent, mount);
  }

  function drawWorkBoardStage(doc, agent, mount) {
    mount.textContent = '';
    var color = (agent && agent.profile_color) || '#7c5cff';
    var agentName = (agent && agent.name) || 'agent';
    var stage = compEl('div', 'board-file-stage');
    var paper = compEl('div', 'board-file-paper');
    stage.appendChild(paper);
    mount.appendChild(stage);
    var nav = compEl('div', 'board-deck-nav');
    nav.appendChild(compEl('span', 'board-deck-info',
      (BOARD_KIND_LABEL[doc.kind] || 'File') + (doc.title ? ' · ' + doc.title : '')));
    mount.appendChild(nav);

    var cursor = compEl('div', 'board-deck-cursor board-file-cursor');
    cursor.style.color = color;
    var arrow = compEl('span', 'board-deck-arrow');
    arrow.innerHTML = '<svg width="13" height="15" viewBox="0 0 13 15" aria-hidden="true"><path d="M1.5 1.2 1.5 12.6 4.9 9.5 7 13.6 8.9 12.6 6.9 8.7 11.3 8.7Z" fill="currentColor" stroke="#fff" stroke-width="1.1"/></svg>';
    var tag = compEl('span', 'board-deck-tag', agentName);
    tag.style.background = color + '22';
    tag.style.color = color;
    cursor.appendChild(arrow);
    cursor.appendChild(tag);

    // The content is the file's own, already built; draw it with the same
    // renderer as the preview, then reveal it as the cursor passes. The
    // renderers clear the mount, so the cursor goes in after them.
    if (doc.kind === 'image' && doc.data_url) {
      var img = document.createElement('img');
      img.className = 'file-preview-img';
      img.src = doc.data_url;
      img.alt = doc.filename || 'image';
      img.style.cssText = 'width:100%;height:auto;display:block';
      paper.appendChild(img);
    } else {
      if (doc.kind === 'flowchart' && doc.nodes) { renderFlowchartPreview(doc, paper); }
      else if (doc.kind === 'wireframe' && doc.blocks) { renderWireframePreview(doc, paper); }
      else if (doc.kind === 'schema' && doc.tables) { renderSchemaPreview(doc, paper); }
      else if ((doc.kind === 'document' || doc.kind === 'project_brief') && doc.sections) { renderDocPreview(doc, paper); }
      else if (doc.kind === 'brainstorm' && doc.groups) { renderBrainstormPreview(doc, paper); }
      else if (doc.kind === 'project_plan' && doc.phases) { renderProjectPlanPreview(doc, paper); }
      else if (doc.kind === 'retro' && (doc.went_well || doc.actions)) { renderRetroPreview(doc, paper); }
      else if (doc.kind === 'sql' && typeof doc.text === 'string') { renderSqlPreview(doc, paper); }
    }
    paper.appendChild(cursor);

    var targets = [];
    paper.querySelectorAll('.fc-node, .wf-block, .sch-table, .doc-h, .doc-p, .doc-ul li, .bs-group, .pp-phase, .rt-col, .sql-code, .file-preview-img')
      .forEach(function (n) { targets.push(n); });
    if (!targets.length) targets.push(paper);
    var i = 0;
    function placeAt(node) {
      var pr = paper.getBoundingClientRect();
      var nr = node.getBoundingClientRect();
      cursor.style.transition = 'transform .18s ease-out,opacity .12s linear';
      cursor.style.opacity = '1';
      cursor.style.transform = 'translate(' + Math.round(nr.left - pr.left) + 'px,' +
        Math.round(nr.top - pr.top + Math.min(nr.height, 60)) + 'px)';
      // Reveal: the element is already real, this only un-hides it.
      node.style.opacity = '1';
    }
    // Long boards would take minutes to reveal node by node; a big document
    // is revealed in bigger batches so the cursor stays a tour, not a wait.
    var batch = Math.max(1, Math.ceil(targets.length / 40));
    targets.forEach(function (n) { n.style.opacity = '0'; n.style.transition = 'opacity .22s linear'; });
    function revealNext() {
      for (var b = 0; b < batch && i < targets.length; b++) placeAt(targets[i++]);
    }
    revealNext();
    function step() {
      if (i >= targets.length) {
        cursor.style.opacity = '0';
        workBoard.docTimer = null;
        return;
      }
      revealNext();
      workBoard.docTimer = setTimeout(step, 130);
    }
    workBoard.docTimer = setTimeout(step, 160);
  }

  // The board shows the file the agent's run produced, as soon as it exists.
  function workBoardShowDoc(att, agent) {
    if (!att || !att.id || !state.workspace) return;
    workBoard.docAtt = att;
    var known = inlineSheets[att.id];
    if (known && known.doc) {
      workBoard.doc = known.doc;
      renderWorkBoard(false);
      return;
    }
    var token = API.getToken ? API.getToken() : null;
    fetch(API.base + '/workspaces/' + state.workspace.id + '/agent-files/' + att.id + '/preview',
      { headers: token ? { Authorization: 'Bearer ' + token } : {} })
      .then(function (r) { if (!r.ok) throw new Error('preview ' + r.status); return r.json(); })
      .then(function (doc) {
        if (!doc) return;
        // Every kind the preview API knows how to return is board-showable;
        // only a document with nothing in it is skipped.
        if (doc.kind === 'pptx') {
          if (!(doc.slides || []).length) return;
        } else if (doc.kind === 'image') {
          if (!doc.data_url) return;
        } else if (BOARD_STAGE_KINDS.indexOf(doc.kind) !== -1) {
          // structured board from the backend
        } else if (!doc.headers && !doc.rows) {
          return;
        }
        inlineSheets[att.id] = { doc: doc, agent: agent, played: true };
        workBoard.doc = doc;
        workBoard.docAtt = att;
        renderWorkBoard(false);
      })
      .catch(function () { /* the chat file chip still works */ });
  }

  // Team mode card: every agent that @everyone put on the team, in its own
  // colour, with the agent currently holding the pen highlighted.
  function renderWorkTeam() {
    var wrap = $('workBoardTeam');
    var list = $('workBoardTeamMembers');
    if (!wrap || !list) return;
    var team = workBoard.team;
    if (!team) { wrap.hidden = true; list.innerHTML = ''; return; }
    wrap.hidden = false;
    list.innerHTML = '';
    var activeStep = workBoard.steps.filter(function (s) { return s.agentId; }).slice(-1)[0];
    var activeId = activeStep ? String(activeStep.agentId) : null;
    (team.members || []).forEach(function (m) {
      var chip = document.createElement('span');
      chip.className = 'work-team-member' + (activeId && String(m.id) === activeId ? ' active' : '');
      chip.style.borderColor = (m.color || '#7c5cff') + '66';
      chip.style.background = (m.color || '#7c5cff') + '14';
      var dotc = document.createElement('span');
      dotc.className = 'work-team-dot';
      dotc.style.background = m.color || '#7c5cff';
      chip.appendChild(dotc);
      chip.appendChild(document.createTextNode(m.name));
      if (activeId && String(m.id) === activeId) {
        var now = document.createElement('span');
        now.className = 'work-team-now';
        now.textContent = 'now';
        chip.appendChild(now);
      }
      list.appendChild(chip);
    });
  }

  function elapsedLabel(startedAt) {
    if (!startedAt) return 'just now';
    var secs = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
    return secs < 5 ? 'just now' : secs + 's';
  }

  function maybeLoadWorkBoardScreen(agentId) {
    if (!agentId || !state.workspace || !API.getAgentComputer) return;
    if (workBoard.computerAgentId && String(workBoard.computerAgentId) === String(agentId)) return;
    API.getAgentComputer(state.workspace.id, agentId).then(function (r) {
      var comp = r && r.computer;
      workBoard.computerAgentId = agentId;
      var screen = $('workBoardScreen');
      var label = $('workBoardScreenLabel');
      if (!screen) return;
      if (comp && (comp.status === 'active' || comp.status === 'starting') && comp.live_url && !workBoard.doc) {
        screen.innerHTML = '';
        var frame = document.createElement('iframe');
        frame.src = comp.live_url;
        frame.title = 'Agent computer';
        frame.setAttribute('allow', 'fullscreen');
        screen.appendChild(frame);
        screen.hidden = false;
        if (label) label.hidden = false;
      } else {
        screen.hidden = true;
        if (label) label.hidden = true;
      }
    }).catch(function () { /* screen is a bonus; steps still show */ });
  }

  function finishWorkBoard(runId, status) {
    if (!workBoard.runId || String(workBoard.runId) !== String(runId)) return;
    var labels = {
      succeeded: ['Done — reply posted in chat', 'done'],
      cancelled: ['Stopped', 'failed'],
      failed: ['Failed — see Activity for details', 'failed'],
    };
    var picked = labels[String(status || '').toLowerCase()] || ['Finished', 'done'];
    workBoard.finished = { label: picked[0], cls: picked[1] };
    renderWorkBoard(true);
  }

  function renderThinkingRows() {
    var container = $('messages');
    if (!container) return;
    Object.keys(state.agentRuns).forEach(function (runId) {
      if (container.querySelector('.agent-thinking[data-run-id="' + runId + '"]')) return;
      container.appendChild(thinkingRow(runId, state.agentRuns[runId]));
    });
    var scroller = $('panelScroll');
    if (scroller && Object.keys(state.agentRuns).length) {
      scroller.scrollTop = scroller.scrollHeight;
    }
  }

  function pruneThinkingRows(validIds) {
    var container = $('messages');
    if (!container) return;
    container.querySelectorAll('.agent-thinking').forEach(function (row) {
      if (!validIds[row.dataset.runId]) row.remove();
    });
  }

  function upsertAgentRun(runId, data) {
    if (!runId) return;
    // @everyone is ONE team turn: the swarm card (goal, team, steps) is the
    // only thing shown. The individual step runs are the team's work inside
    // it, so they must not add their own "agent is working" rows.
    if (data.swarm_run_id) return;
    var status = String(data.status || '').toLowerCase();
    var active = status === 'running' || status === 'queued';
    if (active) {
      var existing = state.agentRuns[runId];
      var agent = agentById(data.agent_id || (existing && existing.agent_id));
      var merged = {
        agent_id: data.agent_id || (existing && existing.agent_id),
        agent_name: data.agent_name || (agent && agent.name) || (existing && existing.agent_name) || '',
        agent_color: data.agent_color || (agent && agent.profile_color) || (existing && existing.agent_color) || '',
        status: status,
        prompt: data.prompt || (existing && existing.prompt) || '',
        tools_used: data.tools_used || (existing && existing.tools_used) || [],
        steps: (existing && existing.steps) || [],
        team: (existing && existing.team) || null,
        swarm_run_id: data.swarm_run_id || (existing && existing.swarm_run_id) || null,
        started_at: existing ? existing.started_at : Date.now()
      };
      state.agentRuns[runId] = merged;
      renderThinkingRows();
      if (workBoard.runId && String(workBoard.runId) === String(runId)) {
        workBoard.prompt = merged.prompt;
        workBoard.team = merged.team;
        workBoard.agentId = merged.agent_id;
        renderWorkBoard(false);
      }
      refreshViewButtons();
    } else {
      finishWorkBoard(runId, status || 'finished');
      delete state.agentRuns[runId];
      var valid = {};
      Object.keys(state.agentRuns).forEach(function (id) { valid[id] = true; });
      pruneThinkingRows(valid);
      // Terminal event without a message payload (failed/cancelled/no-text):
      // resync so the conversation matches the server exactly.
      if (!data.message_id && state.activeChannelId) loadMessages(state.activeChannelId);
    }
  }

  function finishTeam(swarmId, status) {
    var swarm = state.swarms[swarmId];
    if (!swarm) return;
    swarm.status = status;
    if (workBoard.runId && swarm.rowId && String(workBoard.runId) === String(swarm.rowId)) {
      finishWorkBoard(swarm.rowId, status);
    }
    delete state.agentRuns[swarm.rowId];
    var valid = {};
    Object.keys(state.agentRuns).forEach(function (id) { valid[id] = true; });
    pruneThinkingRows(valid);
  }

  function stopAgentRun(runId, row) {
    if (!state.workspace) return;
    var btn = row ? row.querySelector('.thinking-stop') : null;
    var label = btn ? btn.querySelector('span') : null;
    if (btn) btn.disabled = true;
    if (label) label.textContent = 'Stopping…';
    API.cancelAgentRun(state.workspace.id, runId).then(function () {
      toast('Stopped — the agent reply was cancelled');
      upsertAgentRun(runId, { status: 'cancelled' });
    }).catch(function (err) {
      if (btn) btn.disabled = false;
      if (label) label.textContent = 'Stop';
      toast('Could not stop: ' + err.message);
    });
  }

  function wireWorkBoard() {
    var closeBtn = $('workBoardCloseBtn');
    if (closeBtn && closeBtn.dataset.wired !== '1') {
      closeBtn.dataset.wired = '1';
      closeBtn.addEventListener('click', closeWorkBoard);
    }
    var stopBtn = $('workBoardStop');
    if (stopBtn && stopBtn.dataset.wired !== '1') {
      stopBtn.dataset.wired = '1';
      stopBtn.addEventListener('click', function () {
        if (!workBoard.runId) return;
        var row = document.querySelector('.agent-thinking[data-run-id="' + workBoard.runId + '"]');
        stopAgentRun(workBoard.runId, row);
      });
    }
  }

  // Clock: thinking rows keep counting while a run is in flight, and the
  // computer panel's awake time stays honest without reopening it.
  setInterval(function () {
    if ($('computerPanel') && !$('computerPanel').hidden) refreshComputerPanel();
    var container = $('messages');
    if (workBoard.runId) renderWorkBoard(false);
    // Safety net for the open thread: while any run is active in this
    // channel, re-fetch its replies, so a missed websocket event cannot
    // leave an agent's answer invisible until the thread is reopened.
    if (thread.rootId && Object.keys(state.agentRuns).length) loadThreadReplies();
    if (!container || !Object.keys(state.agentRuns).length) return;
    var now = Date.now();
    Object.keys(state.agentRuns).forEach(function (runId) {
      var info = state.agentRuns[runId];
      var row = container.querySelector('.agent-thinking[data-run-id="' + runId + '"]');
      if (!row) return;
      var secs = Math.max(0, Math.floor((now - info.started_at) / 1000));
      var el = row.querySelector('.thinking-elapsed');
      if (el) el.textContent = secs < 5 ? 'just now' : secs + 's';
      if (now - info.started_at > THINKING_MAX_MS) {
        delete state.agentRuns[runId];
        row.remove();
        if (state.activeChannelId) loadMessages(state.activeChannelId);
      }
    });
  }, 1000);

  function renderMessages() {
    var container = $('messages');
    if (!container) return;
    container.innerHTML = '';
    var top = state.messages.filter(function (m) { return !m.parent_id; });
    if (!top.length) {
      var empty = el('div', 'msg-text', 'No messages yet. Say hello below.');
      empty.style.opacity = '.65';
      container.appendChild(empty);
    } else {
      var lastDay = null;
      top.forEach(function (m) {
        var label = dayLabel(m.created_at);
        if (label !== lastDay) {
          lastDay = label;
          var divider = document.createElement('div');
          divider.className = 'day-divider';
          var line1 = document.createElement('span'); line1.className = 'day-line';
          var txt = document.createElement('span'); txt.className = 'day-text'; txt.textContent = label;
          var line2 = document.createElement('span'); line2.className = 'day-line';
          divider.appendChild(line1); divider.appendChild(txt); divider.appendChild(line2);
          container.appendChild(divider);
        }
        container.appendChild(messageRow(m));
      });
    }
    restoreHandoffCards();
    renderThinkingRows();
    var scroller = $('panelScroll');
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  }

  // ---------------- handoffs ----------------
  // One agent handing its work to another. Drawn as a card in the channel:
  // who passed it, who took it, why, and what was passed. Cards are kept per
  // conversation so switching back restores them.
  function handoffCard(data) {
    var card = document.createElement('div');
    card.className = 'handoff-card';
    card.dataset.handoffRunId = data.from_run_id || '';

    var head = document.createElement('div');
    head.className = 'handoff-head';
    var icon = document.createElement('span');
    icon.className = 'handoff-icon';
    icon.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h13"/><path d="M13 6l6 6-6 6"/></svg>';
    var title = document.createElement('span');
    title.className = 'handoff-title';
    title.textContent = 'Agent handoff';
    var when = document.createElement('span');
    when.className = 'handoff-when';
    when.textContent = data.at ? fmtTime(data.at) : '';
    head.appendChild(icon); head.appendChild(title); head.appendChild(when);
    card.appendChild(head);

    var flow = document.createElement('div');
    flow.className = 'handoff-flow';
    var from = document.createElement('span');
    from.className = 'handoff-agent';
    var fromColor = data.from_agent_color || '#7c5cff';
    from.style.setProperty('--hc', fromColor);
    from.style.background = fromColor + '1f';
    from.style.color = fromColor;
    from.textContent = data.from_agent_name || 'An agent';
    var mid = document.createElement('span');
    mid.className = 'handoff-arrow';
    mid.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h14"/><path d="M14 7l5 5-5 5"/></svg>';
    var to = document.createElement('span');
    to.className = 'handoff-agent';
    var toColor = data.to_agent_color || '#7c5cff';
    to.style.setProperty('--hc', toColor);
    to.style.background = toColor + '1f';
    to.style.color = toColor;
    to.textContent = data.to_agent_name || 'another agent';
    flow.appendChild(from); flow.appendChild(mid); flow.appendChild(to);
    card.appendChild(flow);

    if (data.reason) {
      var why = document.createElement('div');
      why.className = 'handoff-reason';
      var whyLabel = document.createElement('span');
      whyLabel.className = 'handoff-label';
      whyLabel.textContent = 'Why';
      var whyText = document.createElement('span');
      whyText.textContent = data.reason;
      why.appendChild(whyLabel); why.appendChild(whyText);
      card.appendChild(why);
    }
    if (data.summary) {
      var passed = document.createElement('div');
      passed.className = 'handoff-summary';
      var sLabel = document.createElement('span');
      sLabel.className = 'handoff-label';
      sLabel.textContent = 'Passed on';
      var sText = document.createElement('span');
      sText.textContent = data.summary;
      passed.appendChild(sLabel); passed.appendChild(sText);
      card.appendChild(passed);
    }
    return card;
  }

  function addHandoffCard(data) {
    if (!state.handoffs) state.handoffs = {};
    var key = state.activeChannelId || 'none';
    if (!state.handoffs[key]) state.handoffs[key] = [];
    if (data.from_run_id && state.handoffs[key].some(function (h) { return h.from_run_id === data.from_run_id; })) return;
    state.handoffs[key].push(data);
    var container = $('messages');
    if (container && state.activeChannelId) {
      container.appendChild(handoffCard(data));
      renderThinkingRows();
      var scroller = $('panelScroll');
      if (scroller) scroller.scrollTop = scroller.scrollHeight;
    }
  }

  function restoreHandoffCards() {
    var container = $('messages');
    if (!container) return;
    var list = (state.handoffs && state.handoffs[state.activeChannelId]) || [];
    list.forEach(function (h) { container.appendChild(handoffCard(h)); });
  }

  function loadHandoffs(conversationId) {
    if (!state.workspace || !conversationId) return Promise.resolve([]);
    return API.listAgentRuns(state.workspace.id, { limit: 50 }).then(function (res) {
      var items = (res && res.items) || res || [];
      if (!state.handoffs) state.handoffs = {};
      state.handoffs[conversationId] = items
        .filter(function (r) { return r.handoff && String(r.conversation_id) === String(conversationId); })
        .sort(function (a, b) { return String(a.created_at) < String(b.created_at) ? -1 : 1; })
        .map(function (r) {
          var h = r.handoff;
          return {
            from_run_id: r.id,
            from_agent_name: (agentById(r.agent_id) || {}).name || 'An agent',
            from_agent_color: (agentById(r.agent_id) || {}).profile_color || '#7c5cff',
            to_agent_id: h.to_agent_id,
            to_agent_name: h.to_agent_name,
            to_agent_color: h.to_agent_color,
            reason: h.reason || '',
            summary: h.summary || '',
            at: h.at
          };
        });
      return state.handoffs[conversationId];
    }).catch(function () { return []; }).then(function (list) {
      // Render once the cards are known, so they sit with their messages.
      if (String(state.activeChannelId) === String(conversationId)) renderMessages();
      return list;
    });
  }

  // ---------------- threads ----------------
  // Replies to one message, shown in the side panel so the channel stays a
  // list of topics. The backend already routes agent replies to a thread
  // message back into that thread; this is the view and the reply box.
  var thread = { rootId: null, root: null, replies: [] };

  function threadReplyCount() {
    var root = state.messages.filter(function (m) { return String(m.id) === String(thread.rootId); })[0];
    if (root && typeof root.reply_count === 'number') return root.reply_count;
    return thread.replies.length;
  }

  function updateThreadBadge() {
    var root = state.messages.filter(function (m) { return String(m.id) === String(thread.rootId); })[0];
    if (root) root.reply_count = thread.replies.length;
    var row = document.querySelector('.msg-row[data-message-id="' + thread.rootId + '"] .msg-reply-btn');
    if (row) {
      var n = thread.replies.length;
      row.lastChild.nodeValue = n ? n + (n === 1 ? ' reply' : ' replies') : 'Reply';
      row.classList.toggle('has-replies', n > 0);
    }
  }

  function renderThread() {
    if (!$('threadRoot')) return;
    var rootMount = $('threadRoot');
    rootMount.innerHTML = '';
    if (thread.root) {
      rootMount.appendChild(messageRow(thread.root, { inThread: true }));
    }
    var list = $('threadReplies');
    list.innerHTML = '';
    thread.replies.forEach(function (m) {
      list.appendChild(messageRow(m, { inThread: true }));
    });
    var n = thread.replies.length;
    var countEl = $('threadCountLabel');
    if (countEl) countEl.textContent = n ? n + (n === 1 ? ' reply' : ' replies') : 'No replies yet';
    var sub = $('threadSub');
    if (sub) sub.textContent = n ? n + (n === 1 ? ' reply' : ' replies') : 'Start the thread';
    updateThreadBadge();
    var scroll = $('threadScroll');
    if (scroll) scroll.scrollTop = scroll.scrollHeight;
  }

  function loadThreadReplies() {
    if (!thread.rootId || !state.activeChannelId || !state.workspace) return Promise.resolve();
    return API.listThread(state.workspace.id, state.activeChannelId, thread.rootId)
      .then(function (msgs) {
        thread.replies = msgs || [];
        renderThread();
      })
      .catch(function (e) { toast('Could not load thread: ' + e.message); });
  }

  function openThread(msg) {
    if (!msg || !state.activeChannelId) return;
    thread.rootId = msg.id;
    thread.root = msg;
    thread.replies = [];
    var nameEl = $('threadName');
    if (nameEl) nameEl.textContent = 'Thread · ' + displayName(msg.author_id);
    var paneEl = $('messagesPane');
    if (paneEl) paneEl.classList.add('thread-open');
    showSidePane('thread');
    renderThread();
    loadThreadReplies();
    setTimeout(function () { if ($('threadInput')) $('threadInput').focus(); }, 120);
  }

  function closeThread() {
    thread.rootId = null;
    thread.root = null;
    thread.replies = [];
    var pane = $('sidePane');
    if (pane && pane.classList.contains('show-thread')) showSidePane(null);
    var paneEl = $('messagesPane');
    if (paneEl) paneEl.classList.remove('thread-open');
  }

  function sendThreadReply() {
    var input = $('threadInput');
    if (!input || !thread.rootId || !state.activeChannelId) return;
    var text = input.value.trim();
    if (!text) return;
    input.value = '';
    API.createMessage(state.workspace.id, state.activeChannelId, { body: text, parent_id: thread.rootId })
      .then(function () { loadThreadReplies(); loadMessages(state.activeChannelId); })
      .catch(function (e) { toast('Reply failed: ' + e.message); input.value = text; });
  }

  function wireThread() {
    var closeBtn = $('threadCloseBtn');
    if (closeBtn) closeBtn.addEventListener('click', closeThread);
    var sendBtn = $('threadSendBtn');
    if (sendBtn) sendBtn.addEventListener('click', sendThreadReply);
    var input = $('threadInput');
    if (input) {
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          sendThreadReply();
        } else if (e.key === 'Escape') {
          closeThread();
        }
      });
    }
  }

  function loadMessages(conversationId) {
    return API.listMessages(state.workspace.id, conversationId, { limit: 100 })
      .then(function (msgs) {
        state.messages = msgs || [];
        renderMessages();
        return state.messages;
      })
      .catch(function (err) {
        toast('Could not load messages: ' + err.message);
        return [];
      });
  }

  function loadPinned(conversationId) {
    return API.listPinned(state.workspace.id, conversationId).then(function (msgs) {
      var list = $('pinnedList');
      if (list) {
        list.innerHTML = '';
        (msgs || []).forEach(function (m) {
          var item = document.createElement('div');
          item.className = 'pinned-item';
          var av = document.createElement('div');
          av.className = 'pinned-avatar' + (isAgentUser(m.author_id) ? ' agent' : '');
          av.textContent = initials(displayName(m.author_id));
          var body = document.createElement('div');
          body.className = 'pinned-body';
          var author = document.createElement('div');
          author.className = 'pinned-author';
          author.textContent = displayName(m.author_id);
          var t = document.createElement('span');
          t.textContent = fmtTime(m.pinned_at || m.created_at);
          author.appendChild(t);
          var txt = document.createElement('div');
          txt.className = 'pinned-text';
          txt.textContent = m.body || '';
          var src = document.createElement('div');
          src.className = 'pinned-source';
          src.textContent = 'Pinned in #' + (currentChannelName() || 'channel');
          body.appendChild(author); body.appendChild(txt); body.appendChild(src);
          var unpin = document.createElement('button');
          unpin.type = 'button';
          unpin.className = 'pinned-unpin';
          unpin.textContent = 'Unpin';
          unpin.addEventListener('click', function () {
            API.unpinMessage(state.workspace.id, conversationId, m.id).then(function () {
              toast('Message unpinned');
              loadPinned(conversationId);
              loadMessages(conversationId);
            }).catch(function (e) { toast(e.message); });
          });
          item.appendChild(av); item.appendChild(body); item.appendChild(unpin);
          list.appendChild(item);
        });
      }
      var empty = $('pinnedEmpty');
      if (empty) empty.hidden = (msgs || []).length > 0;
      return msgs;
    }).catch(function () { return []; });
  }

  function togglePin(msg) {
    if (!state.activeChannelId) return;
    var call = msg.pinned_at
      ? API.unpinMessage(state.workspace.id, state.activeChannelId, msg.id)
      : API.pinMessage(state.workspace.id, state.activeChannelId, msg.id);
    call.then(function () {
      toast(msg.pinned_at ? 'Message unpinned' : 'Message pinned');
      loadMessages(state.activeChannelId);
      loadPinned(state.activeChannelId);
    }).catch(function (e) { toast(e.message); });
  }

  function currentChannelName() {
    var ch = state.channels.filter(function (c) { return c.id === state.activeChannelId; })[0];
    return ch ? ch.name : null;
  }

  function openChannel(channelId) {
    state.activeChannelId = channelId;
    state.agentRuns = {};
    var ch = state.channels.filter(function (c) { return c.id === channelId; })[0];
    if (ch) setChannelHeader(ch.name);
    renderChannelList();
    connectWebSocket(channelId);
    loadMessages(channelId);
    loadHandoffs(channelId);
    loadPinned(channelId);
    loadTasks();
    loadSchedules();
    loadFiles();
    loadBrain();
  }

  function openConversation(convId, name) {
    state.activeChannelId = convId;
    state.agentRuns = {};
    var topicEl2 = $('channelTopic');
    if (topicEl2) topicEl2.style.display = 'none';
    setChannelHeader(name || 'Direct message');
    connectWebSocket(convId);
    loadMessages(convId);
    loadHandoffs(convId);
    loadPinned(convId);
    loadTasks();
  }

  // ---------------- websocket ----------------

  function connectWebSocket(conversationId) {
    if (state.ws) { try { state.ws.close(); } catch (e) {} state.ws = null; }
    if (!state.workspace) return;
    try {
      var ws = new WebSocket(API.wsUrl(state.workspace.id, conversationId));
    } catch (e) { return; }
    state.ws = ws;
    ws.onopen = function () { state.wsRetry = 0; };
    ws.onmessage = function (ev) {
      var data;
      try { data = JSON.parse(ev.data); } catch (e) { return; }
      if (!data || data.type === 'pong') return;
      // agent_run events (status transitions, no message) drive the
      // "is thinking…" rows. Status values are lowercase enum strings
      // (queued/running/succeeded/failed/cancelled) in data.action.
      if (data.type === 'agent_run_activity') {
        var actRunId = data.run_id || data.id;
        if (actRunId && (!data.conversation_id || !state.activeChannelId || String(data.conversation_id) === String(state.activeChannelId))) {
          var actInfo = state.agentRuns[actRunId];
          if (actInfo) {
            actInfo.prompt = data.prompt || actInfo.prompt || '';
            actInfo.tools_used = data.tools_used || actInfo.tools_used || [];
            actInfo.agent_id = data.agent_id || actInfo.agent_id;
          }
          recordWorkStep(actRunId, data.tool, data.at);
          if (workBoard.runId && String(workBoard.runId) === String(actRunId)) {
            workBoard.prompt = data.prompt || workBoard.prompt || '';
            renderWorkBoard(false);
          }
        }
        return;
      }
      if (data.type === 'agent_delta') {
        if (!data.conversation_id || !state.activeChannelId || String(data.conversation_id) === String(state.activeChannelId)) {
          recordAgentDelta(data.run_id, data.text);
        }
        return;
      }
      if (data.type === 'swarm_step') {
        if (!data.conversation_id || !state.activeChannelId || String(data.conversation_id) === String(state.activeChannelId)) {
          recordTeamStep(data.swarm_run_id, data);
        }
        return;
      }
      if (data.type === 'swarm_run') {
        // A team (swarm) is the whole @everyone turn: one card in the chat,
        // one board, and each agent's step arrives as swarm_step.
        var swarmId = data.swarm_run_id;
        if (!swarmId || (data.conversation_id && state.activeChannelId && String(data.conversation_id) !== String(state.activeChannelId))) return;
        var swarm = state.swarms[swarmId];
        var swarmStatus = String(data.action || '').toLowerCase();
        if (!swarm) {
          swarm = state.swarms[swarmId] = {
            id: swarmId,
            rowId: swarmId,
            goal: data.goal || '',
            agentIds: data.agent_ids || [],
            steps: [],
            status: swarmStatus,
            members: (data.agent_ids || []).map(function (id) {
              var a = agentById(id) || {};
              return { id: id, name: a.name || 'Agent', color: a.profile_color || '#7c5cff' };
            })
          };
        }
        swarm.status = swarmStatus;
        if (data.goal) swarm.goal = data.goal;
        if (swarmStatus === 'running' || swarmStatus === 'queued') {
          var teamInfo = {
            agent_id: swarm.rowId ? (state.agentRuns[swarm.rowId] || {}).agent_id : null,
            status: swarmStatus,
            prompt: '@everyone ' + swarmGoalText(swarm.goal),
            tools_used: [],
            steps: swarm.steps.slice(),
            team: { members: swarm.members },
            swarm_run_id: swarmId,
            started_at: (state.agentRuns[swarm.rowId] || {}).started_at || Date.now()
          };
          state.agentRuns[swarm.rowId] = teamInfo;
          renderThinkingRows();
          refreshViewButtons();
        } else if (swarmStatus === 'succeeded' || swarmStatus === 'failed' || swarmStatus === 'cancelled') {
          finishTeam(swarmId, swarmStatus === 'succeeded' ? 'succeeded' : swarmStatus);
        }
        return;
      }
      if (data.type === 'agent_handoff') {
        // One agent passed the work to another: draw the handoff card, then
        // the target's run takes over in the channel.
        if (!data.conversation_id || !state.activeChannelId || String(data.conversation_id) === String(state.activeChannelId)) {
          addHandoffCard(data);
          if (data.from_run_id) {
            finishWorkBoard(data.from_run_id, 'succeeded');
            delete state.agentRuns[data.from_run_id];
            renderThinkingRows();
          }
        }
        return;
      }
      if (data.type === 'agent_run' || data.type === 'agent_run.updated' || data.type === 'agent.run.updated') {
        var runId = data.run_id || data.id;
        var convId = data.conversation_id;
        // Only track runs for the conversation currently open.
        if (runId && (!convId || !state.activeChannelId || String(convId) === String(state.activeChannelId))) {
          var runStatus = String(data.status || data.action || '').toLowerCase();
          upsertAgentRun(runId, {
            status: runStatus,
            agent_id: data.agent_id,
            prompt: data.prompt || '',
            tools_used: data.tools_used || [],
            message_id: data.message_id || null
          });
          if (runStatus === 'failed') toast('Agent run failed — see Activity for details');
          // A run ending in this channel may have posted a thread reply the
          // message event raced ahead of: refresh the open thread too.
          if (thread.rootId && (runStatus === 'succeeded' || runStatus === 'failed' || runStatus === 'cancelled')) {
            loadThreadReplies();
          }
        }
        // The bell is a live count of real runs, so refresh it on every event.
        if (notifState.open) loadNotifications();
        else if (runId) setTimeout(function () { loadNotifications(); }, 400);
        return;
      }
      // Message lifecycle events: server sends flat fields (message_id/body/…);
      // some senders nest the payload. Normalize both shapes.
      var raw = data.message || data.data || data;
      var msg = {
        id: raw.id || raw.message_id,
        conversation_id: raw.conversation_id,
        author_id: raw.author_id,
        parent_id: raw.parent_id || null,
        body: raw.body || '',
        attachments: raw.attachments || data.attachments || [],
        created_at: raw.created_at || null,
        pinned_at: raw.pinned_at || null
      };
      if (msg.id && state.activeChannelId) {
        // Deleted events carry only ids — drop the row if present.
        if (data.action === 'deleted') {
          state.messages = state.messages.filter(function (m) { return m.id !== msg.id; });
          renderMessages();
          return;
        }
        // Ignore events for other conversations (workspace-wide sockets).
        if (msg.conversation_id && String(msg.conversation_id) !== String(state.activeChannelId)) return;
        // A reply message from an agent ends its thinking row. On success the
        // engine broadcasts this as a plain message event (no run status),
        // so clear any thinking row by this agent here. A team's members post
        // through the team card, which the swarm_run event ends.
        if (state.agentBySystemUser[msg.author_id]) {
          var agentId = state.agentBySystemUser[msg.author_id].id;
          Object.keys(state.agentRuns).forEach(function (rid) {
            var rowInfo = state.agentRuns[rid];
            if (rowInfo.team || rowInfo.swarm_run_id) return;
            if (String(rowInfo.agent_id) === String(agentId)) {
              finishWorkBoard(rid, 'succeeded');
              delete state.agentRuns[rid];
            }
          });
        }
        var exists = state.messages.some(function (m) { return m.id === msg.id; });
        if (!exists) {
          state.messages.push(msg);
          renderMessages();
          // Keep the open thread current: a reply to its root (or the root
          // itself changing) refreshes the panel without reopening it.
          if (thread.rootId && (String(msg.parent_id) === String(thread.rootId) || String(msg.id) === String(thread.rootId))) {
            loadThreadReplies();
          }
          // Agent-delivered files (Excel, PPT, flowchart, wireframe, schema,
          // docs, screenshots…): open them straight away in the right-side
          // board preview so whatever the user asked for is on screen.
          if (state.agentBySystemUser[msg.author_id] && msg.attachments && msg.attachments.length) {
            var msgAgent = agentById(state.agentBySystemUser[msg.author_id].id);
            msg.attachments.forEach(function (att) {
              if (!att || !att.id) return;
              openFilePreview(att);
              // The board's screen shows the file, not the steps that made it.
              if (workBoard.runId && att && att.id) {
                workBoardShowDoc(att, msgAgent);
              }
            });
            // The agent's computer shows the file it just made.
            noteComputerDoc(msg);
          }
        }
      }
    };
    ws.onclose = function () {
      if (state.ws !== ws) return;
      state.wsRetry = Math.min(state.wsRetry + 1, 5);
      var delay = 1000 * state.wsRetry;
      setTimeout(function () {
        if (state.activeChannelId) connectWebSocket(state.activeChannelId);
      }, delay);
    };
  }

  // ---------------- tasks ----------------

  function taskUiStatus(task) {
    if (task.status === 'done') return 'done';
    if (task.status === 'cancelled') return 'cancelled';
    if (task.status === 'in_progress') return 'running';
    return 'planned';
  }

  var taskStatusMeta = { running: 'Running', planned: 'Planned', done: 'Done', failed: 'Failed', cancelled: 'Cancelled' };

  function loadTasks() {
    if (!state.workspace) return Promise.resolve([]);
    return API.listTasks(state.workspace.id, { limit: 100 }).then(function (tasks) {
      state.tasks = tasks || [];
      renderTasksLive();
      return state.tasks;
    }).catch(function () { state.tasks = []; renderTasksLive(); return []; });
  }

  function renderTasksLive() {
    renderTasksIntoDom();
  }

  function renderTasksIntoDom() {
    var list = $('tasksList');
    if (!list) return;
    list.innerHTML = '';
    var tasks = state.tasks || [];
    var running = tasks.filter(function (t) { return t.status === 'in_progress'; }).length;
    var runningEl = $('tasksRunning');
    if (runningEl) {
      runningEl.hidden = running === 0;
      runningEl.innerHTML = '';
      if (running > 0) {
        var b = document.createElement('b');
        b.textContent = running === 1 ? '1 agent is working' : running + ' agents are working';
        runningEl.appendChild(b);
        runningEl.appendChild(document.createTextNode(' in this workspace.'));
      }
    }
    tasks.forEach(function (task) {
      var ui = taskUiStatus(task);
      var row = document.createElement('div');
      row.className = 'task-row' + (ui === 'done' ? ' is-done' : '');
      var agentName = task.assignee_id ? displayName(task.assignee_id) : 'Unassigned';
      var av = document.createElement('div');
      av.className = 'task-avatar';
      av.textContent = initials(agentName);
      var body = document.createElement('div');
      body.className = 'task-body';
      var title = document.createElement('div');
      title.className = 'task-title' + (ui === 'done' ? ' done' : ui === 'cancelled' ? ' cancelled' : '');
      title.textContent = task.title;
      var meta = document.createElement('div');
      meta.className = 'task-meta';
      meta.textContent = agentName + ' · ' + (taskStatusMeta[ui] || ui) + (task.priority ? ' · ' + task.priority : '');
      body.appendChild(title); body.appendChild(meta);
      var status = document.createElement('span');
      status.className = 'task-status ' + ui;
      var dot = document.createElement('span');
      dot.className = 'dot';
      status.appendChild(dot);
      status.appendChild(document.createTextNode(taskStatusMeta[ui] || ui));
      row.appendChild(av); row.appendChild(body); row.appendChild(status);

      if (ui === 'planned') {
        var startBtn = document.createElement('button');
        startBtn.type = 'button';
        startBtn.className = 'pinned-unpin';
        startBtn.textContent = 'Start';
        startBtn.addEventListener('click', function () {
          API.updateTask(state.workspace.id, task.id, { status: 'in_progress' })
            .then(function () { loadTasks(); toast('Task started — "' + task.title + '"'); })
            .catch(function (e) { toast(e.message); });
        });
        row.appendChild(startBtn);
      } else if (ui === 'running') {
        var doneBtn = document.createElement('button');
        doneBtn.type = 'button';
        doneBtn.className = 'task-check';
        doneBtn.setAttribute('aria-label', 'Mark done');
        doneBtn.textContent = '✓';
        doneBtn.title = 'Mark done';
        doneBtn.addEventListener('click', function () {
          API.updateTask(state.workspace.id, task.id, { status: 'done' })
            .then(function () {
              loadTasks();
              toast('Task done — "' + task.title + '"');
              if (window.AgentArenaAutomations) window.AgentArenaAutomations.refresh();
            })
            .catch(function (e) { toast(e.message); });
        });
        row.appendChild(doneBtn);
      }
      list.appendChild(row);
    });
    var empty = $('tasksEmpty');
    if (empty) empty.hidden = tasks.length > 0;
  }

  function populateTaskAgentSelect() {
    var sel = $('taskAgentSelect');
    if (!sel) return;
    var current = sel.value;
    sel.innerHTML = '';
    var unassigned = document.createElement('option');
    unassigned.value = '';
    unassigned.textContent = 'Unassigned';
    sel.appendChild(unassigned);
    state.agents.forEach(function (a) {
      var opt = document.createElement('option');
      opt.value = a.id;
      opt.textContent = a.name;
      sel.appendChild(opt);
    });
    if (current) sel.value = current;
  }

  // Calendar "Agents" filter: real workspace agents only. Replaces the
  // page's hardcoded sample list and re-renders whenever agents change.
  function renderCalendarAgentsLive() {
    var wrap = $('calAgentFilters');
    if (!wrap) return;
    wrap.innerHTML = '';
    if (!state.agents.length) {
      var none = document.createElement('div');
      none.className = 'cal-check-row';
      none.style.opacity = '.65';
      none.textContent = 'No agents yet — create one with + Create.';
      wrap.appendChild(none);
      return;
    }
    state.agents.forEach(function (a) {
      var label = document.createElement('label');
      label.className = 'cal-check-row';
      var input = document.createElement('input');
      input.type = 'checkbox';
      input.checked = true;
      var box = document.createElement('span');
      box.className = 'cal-check-box';
      var av = document.createElement('span');
      av.className = 'cal-agent-mini';
      av.style.cssText = 'display:grid;place-items:center;width:20px;height:20px;border-radius:50%;' +
        'background:' + (a.profile_color || '#7c5cff') + '33;border:1.5px solid ' + (a.profile_color || '#7c5cff') + ';font-size:9px;font-weight:700';
      av.textContent = initials(a.name);
      var nm = document.createElement('span');
      nm.textContent = a.name;
      label.appendChild(input); label.appendChild(box); label.appendChild(av); label.appendChild(nm);
      input.addEventListener('change', function () {
        toast(a.name + ' filter ' + (input.checked ? 'on' : 'off'));
      });
      wrap.appendChild(label);
    });
  }

  // Computer panel: bound to the first real workspace agent; each agent can
  // have its own Browser Use cloud computer (Phase 11). The Allow button in
  // app.js is only a local toggle there — live.js owns the real start/stop
  // by intercepting it (capture phase) so app.js's toggle never fires.
  var computerState = { agent: null, computer: null, busy: false, configured: null, agentId: null };
  function renderComputerAgentLive() {
    var agents = state.agents || [];
    var sel = $('computerAgentSelect');
    if (sel) {
      var current = sel.value;
      sel.innerHTML = '';
      agents.forEach(function (a) {
        var opt = document.createElement('option');
        opt.value = a.id;
        opt.textContent = a.name;
        sel.appendChild(opt);
      });
      sel.hidden = !agents.length;
      if (computerState.agentId && agents.some(function (a) { return String(a.id) === String(computerState.agentId); })) {
        sel.value = computerState.agentId;
      } else if (current && agents.some(function (a) { return String(a.id) === String(current); })) {
        sel.value = current;
      }
      computerState.agentId = sel.value || null;
    }
    var first = agents.find(function (a) { return String(a.id) === String(computerState.agentId); }) || agents[0] || null;
    computerState.agent = first;
    if (first) computerState.agentId = first.id;
    window.__computerAgentName = first ? first.name : null;
    var nameEl = $('computerAgentName');
    if (nameEl) nameEl.textContent = first ? first.name : 'No agent';
    refreshComputerPanel();
  }

  function compEl(tag, cls, txt) {
    var d = document.createElement(tag);
    if (cls) d.className = cls;
    if (txt !== undefined && txt !== null) d.textContent = txt;
    return d;
  }

  function computerStatusLabel() {
    var c = computerState.computer;
    if (!computerState.agent) return 'No agent selected.';
    if (computerState.configured === false) return 'Not configured — set BROWSER_USE_API_KEY on the server.';
    if (!c) return 'No computer started yet.';
    if (c.status === 'active' || c.status === 'starting') return 'Running';
    if (c.status === 'stopped') return 'Stopped';
    if (c.status === 'expired') return 'Timed out';
    if (c.status === 'error') return 'Error';
    return c.status;
  }

  function refreshComputerPanel() {
    var agent = computerState.agent;
    var comp = computerState.computer;
    var allowText = $('computerAllowText');
    var allowBtn = $('computerAllowBtn');
    var screenText = $('computerScreenText');
    var awakeEl = $('computerAwakeLabel');
    var pageEl = document.querySelector('.computer-screen-page');
    var addrUrlEl = $('computerAddrUrl');
    var titleEl = $('computerPageTitle');
    var dotEl = null;
    var statusTextEl = null;
    var metaEl = null;
    var loginProfileEl = $('computerLoginProfile');

    var running = !!(comp && (comp.status === 'active' || comp.status === 'starting'));
    if (allowText) {
      if (!agent) allowText.textContent = 'Create an agent to use the computer panel';
      else if (computerState.busy) allowText.textContent = 'Working…';
      else if (computerState.configured === false) allowText.textContent = 'Cloud computers are not configured on the server';
      else if (running) allowText.textContent = agent.name + '’s computer is running';
      else if (comp && comp.status === 'error') allowText.textContent = 'Computer error — try again';
      else allowText.textContent = agent.name + ' asks before using your computer';
    }
    if (allowBtn) {
      allowBtn.textContent = computerState.busy ? '…' : (running ? 'Stop' : 'Allow');
      allowBtn.classList.toggle('on', running);
      allowBtn.disabled = computerState.busy || !agent || computerState.configured === false;
    }
    if (screenText) {
      var msg = computerStatusLabel();
      if (comp && comp.last_error) msg = comp.last_error;
      screenText.textContent = msg;
      // The document surface takes the page when a real file is shown.
      if (computerDoc.doc) screenText.hidden = true;
    }
    if (awakeEl) {
      // Real numbers only: awake time since the computer started and what is
      // left before the provider's time limit, both from the API row.
      if (comp && comp.started_at && running) {
        var start = new Date(comp.started_at).getTime();
        var mins = isNaN(start) ? 0 : Math.max(0, Math.floor((Date.now() - start) / 60000));
        var left = comp.timeout_at
          ? Math.max(0, Math.floor((new Date(comp.timeout_at).getTime() - Date.now()) / 60000))
          : null;
        awakeEl.textContent = 'Awake ' + mins + ' min' + (left === null ? '' : ' · ' + left + ' min left');
      } else if (!agent) {
        awakeEl.textContent = 'No agent selected';
      } else if (computerState.configured === false) {
        awakeEl.textContent = 'Not configured on the server';
      } else if (comp) {
        awakeEl.textContent = computerStatusLabel();
      } else {
        awakeEl.textContent = 'Not running';
      }
    }
    if (pageEl) {
      var old = pageEl.querySelector('.computer-live-frame');
      var docEl = $('computerDoc');
      if (running && comp.live_url) {
        // A live provider view wins over the document surface: it is the real
        // screen. The document stays available the moment the run stops.
        screenText.hidden = true;
        if (docEl) docEl.hidden = true;
        if (!old || old.getAttribute('src') !== comp.live_url) {
          if (old) old.remove();
          var frame = document.createElement('iframe');
          frame.className = 'computer-live-frame';
          frame.src = comp.live_url;
          frame.title = agent.name + ' computer';
          frame.setAttribute('allow', 'fullscreen');
          pageEl.appendChild(frame);
        }
        // Only real values are shown: the provider's live view URL and the
        // agent's name. No invented page address.
        if (addrUrlEl) addrUrlEl.textContent = comp.live_url;
        if (titleEl) titleEl.textContent = agent.name + '’s computer';
      } else {
        if (old) old.remove();
        // With a real file on screen the document surface is the page; the
        // status sentence only takes over when there is nothing to show.
        var hasDoc = !!(computerDoc.doc && docEl);
        screenText.hidden = hasDoc;
        if (docEl) docEl.hidden = !computerDoc.doc;
        if (addrUrlEl) addrUrlEl.textContent = hasDoc ? (computerDoc.doc.filename || 'file') : 'about:blank';
        if (titleEl) titleEl.textContent = hasDoc ? (computerDoc.doc.filename || 'file') : 'about:blank';
      }
    }
    if (dotEl && statusTextEl) {
      var st = computerState.busy ? 'busy' : (comp ? comp.status : '');
      dotEl.className = 'computer-status-dot' + (running ? ' running' : (st === 'error' ? ' error' : ''));
      if (!agent) statusTextEl.textContent = 'No agent selected';
      else if (computerState.busy) statusTextEl.textContent = 'Working…';
      else if (computerState.configured === false) statusTextEl.textContent = 'Not configured on the server';
      else if (!comp) statusTextEl.textContent = 'No computer started yet';
      else if (running) statusTextEl.textContent = agent.name + ' is driving its computer';
      else if (comp.status === 'stopped') statusTextEl.textContent = 'Stopped';
      else if (comp.status === 'expired') statusTextEl.textContent = 'Timed out (30-min limit)';
      else if (comp.status === 'error') statusTextEl.textContent = 'Error';
      else statusTextEl.textContent = comp.status;
      if (metaEl) {
        var meta = '';
        if (comp && comp.started_at && running) {
          var left = comp.timeout_at ? Math.max(0, Math.floor((new Date(comp.timeout_at).getTime() - Date.now()) / 60000)) : null;
          meta = left === null ? '' : ('auto-stops in ~' + left + ' min');
        } else if (comp && comp.session_id) {
          meta = 'session ' + String(comp.session_id).slice(0, 8);
        }
        metaEl.textContent = meta;
      }
    }
  }

  function renderComputerActivity() {
    var box = $('computerActivity');
    if (!box) return;
    box.innerHTML = '';
    var agent = computerState.agent;
    var comp = computerState.computer;
    if (!agent) {
      box.appendChild(compEl('div', 'computer-event', 'No agent activity yet. Create an agent and allow computer use to see its activity here.'));
      return;
    }
    var acts = computerState.activity || [];
    if (acts.length) {
      // Fold consecutive repeats of the same action into one row with a count
      // (start/stop churn would otherwise bury the real activity). Derived
      // from the events themselves, not from a fixed list of actions.
      var folded = [];
      acts.forEach(function (a) {
        var last = folded[folded.length - 1];
        if (last && last.action === a.action) {
          last.count += 1;
          last.latest = a;
        } else {
          folded.push({ action: a.action, count: 1, latest: a });
        }
      });
      folded.forEach(function (group) {
        var a = group.latest;
        var row = compEl('div', 'computer-event');
        var time = a.created_at ? new Date(a.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
        if (time) row.appendChild(compEl('span', 'computer-event-time', time));
        var label = computerActionLabel(group.action);
        if (group.count > 1) label += ' ×' + group.count;
        row.appendChild(compEl('span', '', label));
        box.appendChild(row);
      });
      return;
    }
    if (!comp) {
      box.appendChild(compEl('div', 'computer-event', agent.name + ' has no computer yet. Click Allow to start one.'));
      return;
    }
    var rows = [
      ['Computer', comp.session_id],
      ['Status', comp.status],
      ['Started', comp.started_at ? new Date(comp.started_at).toLocaleString() : '—'],
      ['Ends', comp.timeout_at ? new Date(comp.timeout_at).toLocaleString() : '—'],
    ];
    if (comp.stopped_at) rows.push(['Stopped', new Date(comp.stopped_at).toLocaleString()]);
    if (comp.last_error) rows.push(['Note', comp.last_error]);
    rows.forEach(function (r) {
      box.appendChild(compEl('div', 'computer-event', r[0] + ': ' + r[1]));
    });
  }

  function computerActionLabel(action) {
    var map = {
      'agent_computer.started': 'Computer started',
      'agent_computer.autostarted': 'Computer started automatically',
      'agent_computer.autostart_enabled': 'Agents can start their own computers',
      'agent_computer.autostart_disabled': 'Agents must ask before using computers',
      'agent_computer.stopped': 'Computer stopped',
      'agent_computer.navigate': 'Opened a page on its computer',
      'agent_computer.click': 'Clicked on its computer',
      'agent_computer.type': 'Typed into a page on its computer',
      'agent_computer.screenshot': 'Took a screenshot',
    };
    return map[action] || String(action || 'Activity');
  }

  function maybeLoadComputerActivity() {
    var now = Date.now();
    if (computerState.activityAt && now - computerState.activityAt < 8000) return;
    loadComputerActivity();
  }

  function loadComputerActivity() {
    if (!state.workspace || !API.listActivity) return Promise.resolve(null);
    computerState.activityAt = Date.now();
    return API.listActivity(state.workspace.id, 30).then(function (items) {
      var acts = (items || []).filter(function (a) {
        if (!a || String(a.action || '').indexOf('agent_computer') !== 0) return false;
        var shown = computerState.agent;
        if (!shown) return true;
        // start/stop events carry the agent id; drive events carry it too.
        // Fall back to showing all when target_id is empty (older rows).
        return !a.target_id || String(a.target_id) === String(shown.id);
      });
      computerState.activity = acts;
      renderComputerActivity();
      return acts;
    }).catch(function () { return null; });
  }

  function loadComputerStatus() {
    if (!API.computersStatus) return Promise.resolve(null);
    return API.computersStatus().then(function (s) {
      computerState.configured = !!(s && s.configured);
      return s;
    }).catch(function () { computerState.configured = false; return null; });
  }

  function loadAgentComputer() {
    var agent = computerState.agent;
    if (!agent || !state.workspace || !API.getAgentComputer) {
      computerState.computer = null;
      refreshComputerPanel();
      return Promise.resolve(null);
    }
    return API.getAgentComputer(state.workspace.id, agent.id).then(function (r) {
      computerState.computer = (r && r.computer) || null;
      if (r && typeof r.configured === 'boolean') computerState.configured = r.configured;
      refreshComputerPanel();
      return r;
    }).catch(function () {
      computerState.computer = null;
      refreshComputerPanel();
      return null;
    });
  }

  function startComputer() {
    var agent = computerState.agent;
    if (!agent || !state.workspace || computerState.busy) return;
    computerState.busy = true;
    refreshComputerPanel();
    API.startAgentComputer(state.workspace.id, agent.id).then(function (comp) {
      computerState.computer = comp;
      computerState.busy = false;
      refreshComputerPanel();
      toast(agent.name + ' computer started');
    }).catch(function (err) {
      computerState.busy = false;
      refreshComputerPanel();
      toast('Could not start computer: ' + (err && err.message ? err.message : 'error'));
    });
  }

  function stopComputer() {
    var agent = computerState.agent;
    if (!agent || !state.workspace || computerState.busy) return;
    computerState.busy = true;
    refreshComputerPanel();
    API.stopAgentComputer(state.workspace.id, agent.id).then(function (comp) {
      computerState.computer = comp;
      computerState.busy = false;
      refreshComputerPanel();
      toast(agent.name + ' computer stopped');
    }).catch(function (err) {
      computerState.busy = false;
      refreshComputerPanel();
      toast('Could not stop computer: ' + (err && err.message ? err.message : 'error'));
    });
  }


  function wireComputerLive() {
    var agentSel = $('computerAgentSelect');
    if (agentSel && !agentSel.dataset.wired) {
      agentSel.dataset.wired = '1';
      agentSel.addEventListener('change', function () {
        computerState.agentId = agentSel.value || null;
        computerState.activityAt = 0;
        computerDocClear();
        renderComputerAgentLive();
        loadAgentComputer();
      });
    }
    // Re-sync the dropdown + computer when the panel is opened (app.js owns
    // the open button; observe the hidden flag and refresh on show).
    var panelEl = $('computerPanel');
    if (panelEl && !panelEl.dataset.liveObserved) {
      panelEl.dataset.liveObserved = '1';
      new MutationObserver(function () {
        if (!panelEl.hidden) {
          renderComputerAgentLive();
          loadAgentComputer();
          // Show the newest agent file already in this conversation, so the
          // panel is not blank when it is opened after the run finished.
          for (var k = state.messages.length - 1; k >= 0; k--) {
            var m = state.messages[k];
            if (m && m.attachments && m.attachments.length && state.agentBySystemUser[m.author_id]) {
              noteComputerDoc(m);
              break;
            }
          }
        }
      }).observe(panelEl, { attributes: true, attributeFilter: ['hidden'] });
    }
    var allowBtn = $('computerAllowBtn');
    if (allowBtn) {
      // Capture phase: run the real start/stop and keep app.js's local
      // toggle (which only flips a CSS label) from firing.
      allowBtn.addEventListener('click', function (ev) {
        ev.stopImmediatePropagation();
        ev.preventDefault();
        var c = computerState.computer;
        if (c && (c.status === 'active' || c.status === 'starting')) stopComputer();
        else startComputer();
      }, true);
    }
    var refreshBtn = $('computerRefreshBtn');
    if (refreshBtn) {
      refreshBtn.addEventListener('click', function () {
        loadComputerStatus().then(loadAgentComputer);
      }, true);
    }
    // Reload really reloads the live screen; Back/Forward have no backend
    // capability yet, so they stay disabled instead of pretending to work.
    var reloadBtn = $('computerNavReload');
    if (reloadBtn) {
      reloadBtn.addEventListener('click', function () {
        var frame = document.querySelector('.computer-live-frame');
        if (frame) frame.src = frame.src;
        else loadAgentComputer();
      });
    }
    var panel = $('computerPanel');
    if (panel) {
      panel.addEventListener('click', function (ev) {
        var t = ev.target;
        if (t && t.classList && t.classList.contains('computer-mode-btn') && t.getAttribute('data-mode') === 'Screen') {
          loadAgentComputer();
        }
      });
    }
  }

  // ---------------- files (Company Brain documents) ----------------

  function loadFiles() {
    if (!state.workspace) return Promise.resolve([]);
    return API.listDocuments(state.workspace.id, { limit: 100 }).then(function (docs) {
      state.documents = docs || [];
      renderFilesLive();
      return state.documents;
    }).catch(function () { return []; });
  }

  function renderFilesLive() {
    var grid = $('filesGrid');
    if (!grid) return;
    // Real Company Brain documents only — the page's seed array is empty and
    // this renderer replaces its cards on every load.
    grid.innerHTML = '';
    var docs = state.documents || [];
    docs.forEach(function (d) {
      var kind = fileKindOf(d.original_filename || d.title);
      var card = document.createElement('button');
      card.type = 'button';
      card.className = 'file-card';
      card.setAttribute('aria-label', 'Open file ' + (d.title || d.original_filename));
      var info = document.createElement('div');
      info.className = 'file-info';
      var meta = document.createElement('div');
      meta.className = 'file-meta';
      meta.textContent = displayName(d.uploaded_by_id) + ' · ' + fmtWhen(new Date(d.created_at).getTime()) + ' · ' + d.status + (d.error ? ' · Partial' : '');
      var nm = document.createElement('div');
      nm.className = 'file-name';
      nm.textContent = d.title || d.original_filename;
      var sub = document.createElement('div');
      sub.className = 'file-sub';
      sub.textContent = (d.original_filename || '').split('.').pop().toUpperCase() + ' · ' + fmtSize(d.size_bytes) + ' · ' + (d.extracted_chars || 0) + ' chars extracted';
      info.appendChild(meta); info.appendChild(nm); info.appendChild(sub);
      var thumb = document.createElement('div');
      thumb.className = 'file-thumb';
      thumb.innerHTML = fileThumbIcon(kind);
      card.appendChild(thumb);
      card.appendChild(info);
      card.addEventListener('click', function () {
        toast('"' + (d.title || d.original_filename) + '" — ' + d.status + (d.error ? ' (' + d.error + ')' : ''));
      });
      grid.appendChild(card);
    });
    var empty = $('filesEmpty');
    if (empty) empty.hidden = docs.length > 0;
    var count = $('filesCount');
    if (count) count.textContent = String(docs.length);
  }

  // ---------------- brain ----------------

  // One colour per entity kind the extractor can produce (a few aliases for
  // older data). Unknown kinds fall back to grey, never to a fake colour.
  var BRAIN_KIND_STYLES = {
    person: { color: '#d64545', label: 'People' },
    organization: { color: '#8a6d1f', label: 'Organizations' },
    product: { color: '#2f6fed', label: 'Products' },
    project: { color: '#7c5cff', label: 'Projects' },
    concept: { color: '#9aa1af', label: 'Concepts' },
    technology: { color: '#0e9aa7', label: 'Technology' },
    location: { color: '#22a56b', label: 'Locations' },
    event: { color: '#e8930c', label: 'Events' },
    metric: { color: '#c247a5', label: 'Metrics' },
    user: { color: '#d64545', label: 'People' },
    agent: { color: '#e8930c', label: 'Agents' },
    channel: { color: '#2f6fed', label: 'Channels' },
  };
  var BRAIN_FALLBACK = { color: '#9aa1af', label: 'Other' };

  function brainStyle(kind) {
    return BRAIN_KIND_STYLES[String(kind || '').toLowerCase()] || BRAIN_FALLBACK;
  }

  function kindNamesOf(nodes) {
    var seen = {};
    nodes.forEach(function (node) { seen[String(node.kind || '').toLowerCase()] = true; });
    return Object.keys(seen).filter(Boolean).sort();
  }

  function loadBrain() {
    if (!state.workspace) return Promise.resolve(null);
    return API.brainGraph(state.workspace.id, 200).then(function (graph) {
      state.brain = graph;
      renderBrainLive(graph);
      return graph;
    }).catch(function () { return null; });
  }

  // Force layout over the REAL graph: dots repel, edges pull, and a weak pull
  // to the centre plus per-kind gravity keeps clusters readable. Deterministic
  // (seed by index) so a reload looks the same, and no positions are invented
  // beyond layout of nodes that actually exist.
  function brainLayout(nodes, edges, W, H) {
    var n = nodes.length;
    var pos = {};
    nodes.forEach(function (node, i) {
      var angle = (i / Math.max(n, 1)) * Math.PI * 2;
      var radius = n <= 1 ? 0 : Math.min(W, H) * (0.12 + (i % 4) * 0.07);
      pos[node.id] = { x: W / 2 + Math.cos(angle) * radius, y: H / 2 + Math.sin(angle) * radius };
    });
    // Kind anchors: each kind gets a slot on a ring so its entities cluster.
    var kindNames = Object.keys(nodes.reduce(function (acc, node) {
      acc[String(node.kind || '').toLowerCase()] = true;
      return acc;
    }, {})).sort();
    var anchors = {};
    kindNames.forEach(function (kind, i) {
      var a = (i / Math.max(kindNames.length, 1)) * Math.PI * 2;
      anchors[kind] = {
        x: W / 2 + Math.cos(a) * Math.min(W, H) * 0.22,
        y: H / 2 + Math.sin(a) * Math.min(W, H) * 0.22,
      };
    });

    var ids = nodes.map(function (node) { return node.id; });
    var degree = {};
    ids.forEach(function (id) { degree[id] = 0; });
    edges.forEach(function (e) {
      if (degree[e.source] !== undefined) degree[e.source] += 1;
      if (degree[e.target] !== undefined) degree[e.target] += 1;
    });

    var iterations = n > 120 ? 60 : 120;
    for (var it = 0; it < iterations; it++) {
      var cool = 1 - it / iterations;
      // Repulsion between every pair (n is capped at the API limit, small).
      for (var i = 0; i < n; i++) {
        var a = pos[ids[i]];
        for (var j = i + 1; j < n; j++) {
          var b = pos[ids[j]];
          var dx = a.x - b.x, dy = a.y - b.y;
          var d2 = dx * dx + dy * dy || 0.01;
          if (d2 > 90000) continue; // far enough apart, skip
          var f = (3200 * cool) / d2;
          var d = Math.sqrt(d2);
          var ux = dx / d, uy = dy / d;
          a.x += ux * f; a.y += uy * f;
          b.x -= ux * f; b.y -= uy * f;
        }
      }
      // Edges pull connected nodes together (heavier relations pull harder).
      edges.forEach(function (e) {
        var a = pos[e.source], b = pos[e.target];
        if (!a || !b) return;
        var dx = b.x - a.x, dy = b.y - a.y;
        var d = Math.sqrt(dx * dx + dy * dy) || 0.01;
        var target = 90;
        var strength = 0.02 + Math.min((e.weight || 1), 5) * 0.006;
        var pull = (d - target) * strength * cool;
        var ux = dx / d, uy = dy / d;
        a.x += ux * pull; a.y += uy * pull;
        b.x -= ux * pull; b.y -= uy * pull;
      });
      // Per-kind gravity + gentle centring, then keep inside the canvas.
      nodes.forEach(function (node) {
        var p = pos[node.id];
        var anchor = anchors[String(node.kind || '').toLowerCase()];
        if (anchor) { p.x += (anchor.x - p.x) * 0.012 * cool; p.y += (anchor.y - p.y) * 0.012 * cool; }
        p.x += (W / 2 - p.x) * 0.004;
        p.y += (H / 2 - p.y) * 0.004;
        p.x = Math.max(40, Math.min(W - 40, p.x));
        p.y = Math.max(40, Math.min(H - 40, p.y));
      });
    }
    return { pos: pos, degree: degree };
  }

  function renderBrainLive(graph) {
    var container = $('brainGraph');
    if (!container || !graph) return;
    container.innerHTML = '';
    var nodes = graph.nodes || [];
    var edges = graph.edges || [];
    var counts = graph.counts || {};

    var W = 920, H = 560;
    var layout = brainLayout(nodes, edges, W, H);
    var positions = layout.pos;
    var degree = layout.degree;
    var maxMentions = nodes.reduce(function (m, node) { return Math.max(m, node.mention_count || 0); }, 1);

    // Pan/zoom state lives on the graph element (CSS transform on .brain-graph).
    var view = { x: 0, y: 0, scale: 1 };
    function applyView() {
      container.style.transform = 'translate(' + view.x + 'px,' + view.y + 'px) scale(' + view.scale + ')';
    }

    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    // "none" stretches the drawing to the container exactly like the nodes'
    // percentage positions do; any other value letterboxes the edges away
    // from the dots whenever the canvas aspect ratio differs from 920x560.
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;overflow:visible';
    var maxWeight = edges.reduce(function (m, e) { return Math.max(m, e.weight || 1); }, 1);
    edges.forEach(function (e) {
      var a = positions[e.source], b = positions[e.target];
      if (!a || !b) return;
      var line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
      line.setAttribute('x2', b.x); line.setAttribute('y2', b.y);
      var w = (e.weight || 1) / maxWeight;
      line.setAttribute('stroke', 'rgba(120,130,150,' + (0.22 + w * 0.35) + ')');
      line.setAttribute('stroke-width', (0.8 + w * 2).toFixed(2));
      line.setAttribute('stroke-linecap', 'round');
      svg.appendChild(line);
    });
    container.appendChild(svg);

    if (!nodes.length) {
      var empty = document.createElement('div');
      empty.className = 'brain-empty-msg';
      empty.textContent = 'No knowledge extracted yet. Upload a document in Files — entities and relationships extracted from its real text will appear here.';
      empty.style.cssText = 'position:absolute;inset:0;display:grid;place-items:center;text-align:center;padding:24px;opacity:.7;max-width:480px;margin:auto';
      container.appendChild(empty);
    }

    var buttons = {};
    nodes.forEach(function (node) {
      var pos = positions[node.id];
      var style = brainStyle(node.kind);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'brain-node';
      btn.dataset.kind = node.kind || '';
      btn.dataset.name = node.name || '';
      btn.dataset.mentions = String(node.mention_count || 0);
      btn.setAttribute('aria-label', (node.name || 'node') + ' node');
      btn.style.left = ((pos.x / W) * 100) + '%';
      btn.style.top = ((pos.y / H) * 100) + '%';
      var mentions = node.mention_count || 0;
      var size = 14 + Math.min(Math.sqrt(mentions + 1) * 9, 34) + Math.min(degree[node.id] || 0, 8) * 1.5;
      btn.style.width = size + 'px';
      btn.style.height = size + 'px';
      btn.style.background = style.color;
      if (mentions >= maxMentions * 0.6) btn.classList.add('hub');
      btn.title = (node.name || '') + ' (' + (node.kind || '') + ') · ' + mentions + ' mentions';
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        selectBrainNode(node, btn);
      });
      buttons[node.id] = btn;
      container.appendChild(btn);
    });

    var selectedId = null;
    function selectBrainNode(node, btn) {
      selectedId = node.id;
      var neighbours = {};
      edges.forEach(function (e) {
        if (e.source === node.id) neighbours[e.target] = true;
        if (e.target === node.id) neighbours[e.source] = true;
      });
      Object.keys(buttons).forEach(function (id) {
        buttons[id].classList.toggle('selected', id === node.id);
        buttons[id].classList.toggle('dim', id !== node.id && !neighbours[id]);
      });
      var title = $('brainRightTitle');
      var refs = $('brainRefCount');
      if (title) title.textContent = node.name || 'Node';
      if (refs) refs.textContent = String(node.mention_count || 0);
      toast((node.name || 'Node') + ' — ' + (node.kind || 'entity') + ' · ' +
        (node.mention_count || 0) + ' mentions · ' + Object.keys(neighbours).length + ' connections' +
        (node.description ? ' · ' + node.description : ''));
    }

    // Kind filters: "All" plus one per kind that actually exists in the graph.
    var filterBar = $('brainFilters');
    if (filterBar) {
      filterBar.innerHTML = '';
      var filterKinds = ['All'].concat(kindNamesOf(nodes));
      filterKinds.forEach(function (kind, i) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'brain-filter' + (i === 0 ? ' active' : '');
        b.dataset.filter = kind;
        b.textContent = kind === 'All' ? 'All' : brainStyle(kind).label;
        b.addEventListener('click', function () {
          filterBar.querySelectorAll('.brain-filter').forEach(function (x) { x.classList.remove('active'); });
          b.classList.add('active');
          var want = kind.toLowerCase();
          nodes.forEach(function (node) {
            var btn = buttons[node.id];
            if (btn) btn.style.display = want === 'all' || String(node.kind || '').toLowerCase() === want ? '' : 'none';
          });
        });
        filterBar.appendChild(b);
      });
    }

    // Click empty canvas clears the selection and restores every node.
    container.addEventListener('click', function () {
      selectedNodeReset();
    });
    function selectedNodeReset() {
      selectedId = null;
      Object.keys(buttons).forEach(function (id) {
        buttons[id].classList.remove('selected', 'dim');
      });
    }

    // Drag to pan (handlers live on the canvas element, never on window, so a
    // re-render cannot stack duplicate listeners).
    var dragEl = $('brainCanvas') || container;
    var dragging = false, lastX = 0, lastY = 0;
    container.addEventListener('pointerdown', function (ev) {
      if (ev.target.closest('.brain-node')) return;
      dragging = true; lastX = ev.clientX; lastY = ev.clientY;
      dragEl.style.cursor = 'grabbing';
      try { dragEl.setPointerCapture(ev.pointerId); } catch (err) { /* older browsers */ }
    });
    dragEl.addEventListener('pointermove', function (ev) {
      if (!dragging) return;
      view.x += ev.clientX - lastX; view.y += ev.clientY - lastY;
      lastX = ev.clientX; lastY = ev.clientY;
      applyView();
    });
    dragEl.addEventListener('pointerup', function () {
      dragging = false;
      dragEl.style.cursor = '';
    });

    var canvas = dragEl;
    canvas.addEventListener('wheel', function (ev) {
      ev.preventDefault();
      view.scale = Math.max(0.4, Math.min(2.5, view.scale * (ev.deltaY < 0 ? 1.1 : 0.9)));
      applyView();
    }, { passive: false });
    var zoomIn = $('brainZoomIn'), zoomOut = $('brainZoomOut'), zoomFit = $('brainZoomFit');
    if (zoomIn) zoomIn.onclick = function () { view.scale = Math.min(2.5, view.scale * 1.15); applyView(); };
    if (zoomOut) zoomOut.onclick = function () { view.scale = Math.max(0.4, view.scale / 1.15); applyView(); };
    if (zoomFit) zoomFit.onclick = function () { view = { x: 0, y: 0, scale: 1 }; applyView(); };

    // Real counters in the side panel (no invented numbers).
    var things = $('brainThingsCount');
    if (things) things.textContent = String(nodes.length);
    var treeCounts = document.querySelectorAll('.tree-count');
    if (treeCounts[0]) treeCounts[0].textContent = String(counts.entities_total !== undefined ? counts.entities_total : nodes.length);
    var refsEl = $('brainRefCount');
    if (refsEl && !nodes.length) refsEl.textContent = '0';
    var kindRows = document.querySelectorAll('.brain-kind-row');
    var byKind = (counts && counts.by_kind) || {};
    var kindOrder = Object.keys(byKind).sort(function (a, b) { return byKind[b] - byKind[a]; });
    var legend = $('brainLegend');
    if (legend) {
      legend.innerHTML = '';
      kindOrder.slice(0, 4).forEach(function (kind) {
        var span = document.createElement('span');
        var dot = document.createElement('i');
        dot.className = 'dot';
        dot.style.background = brainStyle(kind).color;
        span.appendChild(dot);
        span.appendChild(document.createTextNode(brainStyle(kind).label));
        legend.appendChild(span);
      });
      var sep = document.createElement('span');
      sep.className = 'legend-sep';
      legend.appendChild(sep);
      var hint = document.createElement('span');
      hint.innerHTML = '<i class="dot dot-grey small"></i>Bigger dots are referred to more';
      legend.appendChild(hint);
    }
    kindRows.forEach(function (row, i) {
      var kind = kindOrder[i];
      var head = row.querySelector('.brain-kind-head span');
      var num = row.querySelector('.brain-kind-head span:last-child');
      var bar = row.querySelector('.brain-kind-bar i');
      var note = row.querySelector('.brain-kind-note');
      if (kind) {
        if (head) head.textContent = brainStyle(kind).label;
        if (num) num.textContent = String(byKind[kind]);
        if (bar) bar.style.width = Math.min(100, (byKind[kind] / Math.max(nodes.length, 1)) * 100) + '%';
        if (note) note.textContent = byKind[kind] + (byKind[kind] === 1 ? ' thing' : ' things');
      } else {
        if (head) head.textContent = 'No kind yet';
        if (num) num.textContent = '0';
        if (bar) bar.style.width = '0%';
        if (note) note.textContent = '0 things';
      }
    });
  }

  // ---------------- agents modals (live data into existing renderers) ----------------

  function renderYourAgentsLive() {
    var list = $('yourAgentsList');
    if (!list) return;
    list.innerHTML = '';
    state.agents.forEach(function (agent) {
      var row = document.createElement('div');
      row.className = 'your-agent-row';
      var av = document.createElement('span');
      av.className = 'your-agent-av';
      av.textContent = initials(agent.name);
      av.style.cssText = 'display:grid;place-items:center;width:38px;height:38px;border-radius:50%;background:' +
        (agent.profile_color || '#7c5cff') + '33;border:2px solid ' + (agent.profile_color || '#7c5cff') + ';font-weight:700;flex:none';
      var text = document.createElement('div');
      text.className = 'your-agent-text';
      var nm = document.createElement('div');
      nm.className = 'your-agent-name';
      nm.textContent = agent.name;
      var sub = document.createElement('div');
      sub.className = 'your-agent-sub';
      sub.textContent = agent.description || ('@' + agent.slug);
      text.appendChild(nm); text.appendChild(sub);
      row.appendChild(av); row.appendChild(text);

      var modeBtn = document.createElement('button');
      modeBtn.type = 'button';
      modeBtn.className = 'your-agent-mode' + (!agent.is_active ? ' manual' : '');
      modeBtn.textContent = agent.is_active ? 'Auto' : 'Manual';
      modeBtn.addEventListener('click', function () {
        API.updateAgent(state.workspace.id, agent.id, { is_active: !agent.is_active })
          .then(function (updated) {
            agent.is_active = updated.is_active;
            renderYourAgentsLive();
            renderPinnedAgents();
            toast('Agent "' + agent.name + '" is now ' + (agent.is_active ? 'active' : 'paused'));
          }).catch(function (e) { toast(e.message); });
      });
      row.appendChild(modeBtn);

      var invokeBtn = document.createElement('button');
      invokeBtn.type = 'button';
      invokeBtn.className = 'your-agent-edit';
      invokeBtn.textContent = 'Invoke';
      invokeBtn.addEventListener('click', function () {
        var prompt = 'Hello from ' + (currentChannelName() || 'the workspace') + ' — please introduce yourself and what you can help with.';
        API.invokeAgent(state.workspace.id, agent.id, {
          prompt: prompt,
          conversation_id: state.activeChannelId || null,
          post_reply: true,
        }).then(function () {
          toast(agent.name + ' invoked — watch the channel for its reply');
          setTimeout(function () { if (state.activeChannelId) loadMessages(state.activeChannelId); }, 1200);
        }).catch(function (e) { toast(e.message); });
      });
      row.appendChild(invokeBtn);

      var delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'your-agent-unpin';
      delBtn.textContent = 'Delete';
      delBtn.addEventListener('click', function () {
        if (!confirm('Delete agent "' + agent.name + '"?')) return;
        API.deleteAgent(state.workspace.id, agent.id).then(function () {
          toast('Agent "' + agent.name + '" deleted');
          loadAgents();
        }).catch(function (e) { toast(e.message); });
      });
      row.appendChild(delBtn);
      list.appendChild(row);
    });
    var empty = $('yourAgentsEmpty');
    if (empty) empty.hidden = state.agents.length !== 0;
    var count = $('membersAgentsCount');
    if (count) count.textContent = String(state.agents.length);
  }

  function renderMembersAgentsLive() {
    var list = $('membersAgentsList');
    if (!list) return;
    // The original renderer owns this list with mock data; we re-render the
    // same row shape from live agents and keep the page's blob helpers if any.
    list.innerHTML = '';
    var linkedIds = {};
    // inChannel is best-effort: fetched per open in refreshMembersModal.
    state.agents.forEach(function (agent) {
      var row = document.createElement('div');
      row.className = 'member-row';
      var av = document.createElement('span');
      av.className = 'member-av';
      av.textContent = initials(agent.name);
      av.style.cssText = 'background:' + (agent.profile_color || '#7c5cff') + '33';
      var text = document.createElement('div');
      text.className = 'member-text';
      var nm = document.createElement('div');
      nm.className = 'member-name';
      nm.textContent = agent.name;
      var sub = document.createElement('div');
      sub.className = 'member-sub';
      sub.textContent = agent.description || ('@' + agent.slug);
      text.appendChild(nm); text.appendChild(sub);
      row.appendChild(av); row.appendChild(text);
      var addBtn = document.createElement('button');
      addBtn.type = 'button';
      addBtn.className = 'member-add-btn';
      addBtn.textContent = 'Add';
      addBtn.addEventListener('click', function () {
        if (!state.activeChannelId) { toast('Open a channel first'); return; }
        API.linkAgent(state.workspace.id, state.activeChannelId, { agent_id: agent.id, respond_mode: 'mention' })
          .then(function () { toast(agent.name + ' added to this channel (@' + agent.slug + ' to invoke)'); })
          .catch(function (e) { toast(e.message); });
      });
      row.appendChild(addBtn);
      list.appendChild(row);
    });
    var empty = $('membersAgentsEmpty');
    if (empty) empty.hidden = state.agents.length !== 0;
  }

  function refreshMembersModal() {
    var list = $('membersPeopleList');
    if (list && state.members) {
      list.innerHTML = '';
      state.members.forEach(function (m) {
        var name = state.membersById[m.user_id] || 'Member';
        var row = document.createElement('div');
        row.className = 'member-row';
        var av = document.createElement('span');
        av.className = 'member-av';
        av.textContent = initials(name);
        var text = document.createElement('div');
        text.className = 'member-text';
        var nm = document.createElement('div');
        nm.className = 'member-name';
        nm.textContent = name + (state.me && m.user_id === state.me.user_id ? ' (you)' : '');
        var sub = document.createElement('div');
        sub.className = 'member-sub';
        sub.textContent = m.role === 'manager' ? 'Manager' : 'Member';
        text.appendChild(nm); text.appendChild(sub);
        row.appendChild(av); row.appendChild(text);
        list.appendChild(row);
      });
    }
    renderMembersAgentsLive();
  }

  // ---------------- send message ----------------

  function sendLiveMessage(text, scope) {
    if (!state.online || !state.activeChannelId) return false;
    var payload = { body: text };
    if (scope) payload.everyone_scope = scope;
    API.createMessage(state.workspace.id, state.activeChannelId, payload)
      .then(function () { loadMessages(state.activeChannelId); })
      .catch(function (e) { toast('Send failed: ' + e.message); });
    return true;
  }

  // Wrap the real send: if the text contains @everyone and no scope was
  // chosen yet, open "Who is @everyone for?" and hold the send. Once a
  // scope is chosen we send right away with everyone_scope attached.
  function trySendWithEveryone(input) {
    var text = input.value.trim();
    if (!text) return;
    if (/@everyone\b/i.test(text) && !everyoneScope) {
      chooseEveryoneScope(true);
      return;
    }
    var scope = /@everyone\b/i.test(text) ? (everyoneScope || 'both') : null;
    everyoneScope = null;
    sendLiveMessage(text, scope);
    input.value = '';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  }

  // ---------------- override handlers (capture phase, before page handlers for send) ----------------

  function wireSend() {
    var input = $('msgInput');
    if (!input) return;
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey) {
        var text = input.value.trim();
        if (text && state.online) {
          // Let our handler run and stop the page's local-only append.
          e.preventDefault();
          e.stopImmediatePropagation();
          trySendWithEveryone(input);
        }
      } else if (e.key === 'Escape' && $('everyoneBackdrop')) {
        closeEveryoneModal();
      }
    }, true);
    var sendBtn = $('sendBtn');
    if (sendBtn) {
      sendBtn.addEventListener('click', function (e) {
        var text = input.value.trim();
        if (text && state.online) {
          e.preventDefault();
          e.stopImmediatePropagation();
          trySendWithEveryone(input);
        }
      }, true);
    }
  }


  // ---------------- composer tools: @mention picker, emoji, AA wrap, voice ----------------

  var EMOJIS = ['😀', '😂', '😍', '👍', '👎', '🎉', '🔥', '❤️', '✨', '🙏', '👏', '💡', '✅', '🚀', '👀', '💯'];

  function insertAtCursor(textarea, text) {
    if (!textarea) return;
    var start = textarea.selectionStart == null ? textarea.value.length : textarea.selectionStart;
    var end = textarea.selectionEnd == null ? textarea.value.length : textarea.selectionEnd;
    textarea.value = textarea.value.slice(0, start) + text + textarea.value.slice(end);
    var pos = start + text.length;
    textarea.focus();
    try { textarea.setSelectionRange(pos, pos); } catch (e) {}
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function wrapSelection(textarea, before, after) {
    if (!textarea) return;
    var start = textarea.selectionStart == null ? 0 : textarea.selectionStart;
    var end = textarea.selectionEnd == null ? textarea.value.length : textarea.selectionEnd;
    var sel = textarea.value.slice(start, end) || 'text';
    var next = before + sel + after;
    textarea.value = textarea.value.slice(0, start) + next + textarea.value.slice(end);
    textarea.focus();
    try { textarea.setSelectionRange(start, start + next.length); } catch (e) {}
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function closeComposerPopovers() {
    ['mentionPopover', 'emojiPopover', 'fmtPopover'].forEach(function (id) {
      var pop = $(id);
      if (pop) pop.hidden = true;
    });
  }

  function buildComposerPopovers() {
    var composer = $('composer');
    if (!composer || $('mentionPopover')) return;
    composer.style.position = 'relative';
    var popStyle = 'position:absolute;left:12px;bottom:calc(100% + 10px);z-index:60;background:#fff;border:1px solid #e4e7ec;' +
      'border-radius:14px;box-shadow:0 14px 36px rgba(31,38,55,.18);padding:8px;max-width:min(92vw,320px)';

    var mention = document.createElement('div');
    mention.id = 'mentionPopover';
    mention.hidden = true;
    mention.setAttribute('role', 'listbox');
    mention.setAttribute('aria-label', 'Mention an agent');
    mention.style.cssText = popStyle;
    composer.appendChild(mention);

    var emoji = document.createElement('div');
    emoji.id = 'emojiPopover';
    emoji.hidden = true;
    emoji.setAttribute('aria-label', 'Emoji picker');
    emoji.style.cssText = popStyle + 'display:grid;grid-template-columns:repeat(8,34px);gap:2px';
    EMOJIS.forEach(function (e) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'tool-btn';
      b.style.cssText = 'width:34px;height:34px;font-size:18px';
      b.textContent = e;
      b.setAttribute('aria-label', 'Insert ' + e);
      b.addEventListener('click', function () {
        insertAtCursor($('msgInput'), e);
        closeComposerPopovers();
      });
      emoji.appendChild(b);
    });
    composer.appendChild(emoji);

    var fmt = document.createElement('div');
    fmt.id = 'fmtPopover';
    fmt.hidden = true;
    fmt.setAttribute('aria-label', 'Text formatting');
    fmt.style.cssText = popStyle + 'display:flex;gap:4px';
    [
      ['B', '**', '**', 'Bold'],
      ['I', '*', '*', 'Italic'],
      ['`code`', '`', '`', 'Inline code'],
      ['• list', '\n• ', '', 'Bullet line']
    ].forEach(function (spec) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'tool-btn';
      b.textContent = spec[0];
      b.setAttribute('aria-label', spec[3]);
      b.addEventListener('click', function () {
        var ta = $('msgInput');
        if (!ta) return;
        if (spec[3] === 'Bullet line') insertAtCursor(ta, spec[1]);
        else wrapSelection(ta, spec[1], spec[2]);
        closeComposerPopovers();
      });
      fmt.appendChild(b);
    });
    composer.appendChild(fmt);
  }

  function openMentionPopover() {
    var pop = $('mentionPopover');
    var ta = $('msgInput');
    if (!pop) return;
    pop.innerHTML = '';
    if (!state.agents.length) {
      var empty = document.createElement('div');
      empty.style.cssText = 'padding:8px 10px;font-size:13px;color:#6b7382;max-width:260px';
      empty.textContent = 'No agents yet. Create one with + Create → Agent, then mention it here.';
      pop.appendChild(empty);
    }
    // @everyone: one tag for all linked agents (scope chosen right after).
    var everyoneRow = document.createElement('button');
    everyoneRow.type = 'button';
    everyoneRow.style.cssText = 'display:flex;align-items:center;gap:9px;width:100%;text-align:left;background:none;border:0;padding:7px 8px;border-radius:9px;cursor:pointer;font:inherit;color:inherit';
    var evAv = document.createElement('span');
    evAv.textContent = '@∀';
    evAv.style.cssText = 'display:grid;place-items:center;width:30px;height:30px;border-radius:50%;flex:none;background:#eef0ff;border:2px solid #7c5cff;font-weight:700;font-size:13px;color:#5b4bd6';
    var evText = document.createElement('span');
    evText.style.cssText = 'min-width:0';
    var evNm = document.createElement('span');
    evNm.textContent = '@everyone';
    evNm.style.cssText = 'font-weight:600;font-size:13.5px';
    var evSub = document.createElement('div');
    evSub.textContent = 'All ' + state.agents.length + ' agents answer';
    evSub.style.cssText = 'font-size:12px;color:#6b7382;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:230px';
    evText.appendChild(evNm); evText.appendChild(evSub);
    everyoneRow.appendChild(evAv); everyoneRow.appendChild(evText);
    everyoneRow.addEventListener('click', function () {
      chooseEveryoneScope();
    });
    pop.appendChild(everyoneRow);
    var divider = document.createElement('div');
    divider.style.cssText = 'height:1px;background:#eef0f3;margin:5px 4px';
    pop.appendChild(divider);
    state.agents.forEach(function (a) {
      var row = document.createElement('button');
      row.type = 'button';
      row.style.cssText = 'display:flex;align-items:center;gap:9px;width:100%;text-align:left;background:none;border:0;padding:7px 8px;border-radius:9px;cursor:pointer;font:inherit;color:inherit';
      var av = document.createElement('span');
      av.textContent = initials(a.name);
      av.style.cssText = 'display:grid;place-items:center;width:30px;height:30px;border-radius:50%;flex:none;' +
        'background:' + (a.profile_color || '#7c5cff') + '33;border:2px solid ' + (a.profile_color || '#7c5cff') + ';font-weight:700;font-size:12px';
      var text = document.createElement('span');
      text.style.cssText = 'min-width:0';
      var nm = document.createElement('span');
      nm.textContent = '@' + a.slug;
      nm.style.cssText = 'font-weight:600;font-size:13.5px';
      var sub = document.createElement('div');
      sub.textContent = a.description || a.name;
      sub.style.cssText = 'font-size:12px;color:#6b7382;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:230px';
      text.appendChild(nm); text.appendChild(sub);
      row.appendChild(av); row.appendChild(text);
      row.addEventListener('click', function () {
        insertAtCursor($('msgInput'), '@' + a.slug + ' ');
        closeComposerPopovers();
      });
      pop.appendChild(row);
    });
    pop.hidden = false;
  }

  // ---- @everyone scope chooser ----
  // Typing @everyone in the composer (or picking it from the mention popover)
  // opens "Who is @everyone for?" before anything is sent. The choice is
  // stored on the composer; on send it becomes a payload flag the backend
  // expands (people = notify members, agents = run every linked agent).
  var everyoneScope = null; // null | 'people' | 'agents' | 'both'
  var everyonePendingSend = false; // modal opened by a Send attempt -> send right after picking

  function everyoneCounts() {
    var members = (state.members || []).filter(function (m) { return !state.me || String(m.user_id) !== String(state.me.user_id); });
    return { people: members.length, agents: (state.agents || []).length };
  }

  function closeEveryoneModal() {
    var bd = $('everyoneBackdrop');
    if (bd) bd.remove();
    everyonePendingSend = false;
  }

  function chooseEveryoneScope(fromSend) {
    everyonePendingSend = !!fromSend;
    closeComposerPopovers();
    var counts = everyoneCounts();
    var bd = document.createElement('div');
    bd.id = 'everyoneBackdrop';
    bd.className = 'modal-backdrop';
    bd.style.cssText = 'position:fixed;inset:0;background:rgba(24,28,38,.42);backdrop-filter:blur(3px);z-index:120;display:flex;align-items:center;justify-content:center;padding:20px';
    var card = document.createElement('div');
    card.className = 'modal-card';
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-modal', 'true');
    card.setAttribute('aria-label', 'Who is everyone for?');
    card.style.cssText = 'background:#fff;border-radius:22px;box-shadow:0 24px 60px rgba(20,24,38,.28);padding:26px 28px;width:min(680px,94vw)';
    var head = document.createElement('div');
    head.style.cssText = 'display:flex;align-items:center;justify-content:space-between;margin-bottom:6px';
    var title = document.createElement('h2');
    title.style.cssText = 'margin:0;font-size:21px;font-weight:700;color:#15181d';
    title.textContent = 'Who is @everyone for?';
    var closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'head-icon';
    closeBtn.setAttribute('aria-label', 'Close');
    closeBtn.innerHTML = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>';
    closeBtn.addEventListener('click', closeEveryoneModal);
    head.appendChild(title); head.appendChild(closeBtn);
    card.appendChild(head);
    var grid = document.createElement('div');
    grid.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:14px';
    var peopleIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><circle cx="9" cy="8" r="3.4"/><path d="M3.5 19c.6-3 2.8-4.5 5.5-4.5S13.9 16 14.5 19"/><circle cx="17" cy="9" r="2.6"/><path d="M16 14.7c2.3.2 3.9 1.6 4.4 4.3"/></svg>';
    var agentIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="4.5" y="8" width="15" height="11" rx="3"/><path d="M12 8V4.5M8.5 13.5h.01M15.5 13.5h.01"/></svg>';
    [
      ['people', peopleIcon, 'People', counts.people === 1 ? '1 person is notified; agents stay quiet.' : ('Nobody else is notified; agents stay quiet.')],
      ['agents', agentIcon, 'Agents', 'All ' + counts.agents + (counts.agents === 1 ? ' agent answers' : ' agents answer') + '; nobody is notified.'],
      ['both', peopleIcon + agentIcon, 'Both', 'Nobody else is notified and all ' + counts.agents + (counts.agents === 1 ? ' agent answers.' : ' agents answer.')]
    ].forEach(function (spec) {
      var opt = document.createElement('button');
      opt.type = 'button';
      opt.style.cssText = 'text-align:left;background:#fff;border:1px solid #e4e7ec;border-radius:16px;padding:16px 18px;cursor:pointer;font:inherit;display:flex;flex-direction:column;gap:6px;min-height:104px';
      opt.addEventListener('mouseenter', function () { opt.style.borderColor = '#c9cdd6'; });
      opt.addEventListener('mouseleave', function () { opt.style.borderColor = '#e4e7ec'; });
      var top = document.createElement('span');
      top.style.cssText = 'display:flex;align-items:center;justify-content:space-between;width:100%;color:#15181d';
      var label = document.createElement('span');
      label.style.cssText = 'display:inline-flex;align-items:center;gap:7px;font-weight:700;font-size:15.5px';
      label.innerHTML = spec[1];
      var labText = document.createElement('span');
      labText.textContent = spec[2];
      label.appendChild(labText);
      var radio = document.createElement('span');
      radio.style.cssText = 'width:20px;height:20px;border-radius:50%;border:1.5px solid #c9cdd6;flex:none;background:#fff';
      top.appendChild(label); top.appendChild(radio);
      var desc = document.createElement('span');
      desc.style.cssText = 'font-size:13.5px;line-height:1.45;color:#5b6a84';
      desc.textContent = spec[3];
      opt.appendChild(top); opt.appendChild(desc);
      opt.addEventListener('click', function () {
        var shouldSend = everyonePendingSend;
        everyoneScope = spec[0];
        closeEveryoneModal();
        var ta = $('msgInput');
        if (ta) {
          if (!/@everyone\b/i.test(ta.value)) insertAtCursor(ta, '@everyone ');
          ta.focus();
        }
        toast(spec[2] === 'Both' ? '@everyone will notify people and wake all agents'
          : spec[2] === 'Agents' ? '@everyone will wake all ' + counts.agents + ' agents'
          : '@everyone will notify people only');
        if (shouldSend && ta) trySendWithEveryone(ta);
      });
      grid.appendChild(opt);
    });
    card.appendChild(grid);
    bd.appendChild(card);
    bd.addEventListener('click', function (e) { if (e.target === bd) closeEveryoneModal(); });
    document.body.appendChild(bd);
    closeBtn.focus();
  }

  function toggleComposerPopover(id) {
    var pop = $(id);
    if (!pop) return;
    var wasHidden = pop.hidden;
    closeComposerPopovers();
    if (wasHidden) {
      if (id === 'mentionPopover') openMentionPopover();
      else pop.hidden = false;
      var ta = $('msgInput');
      if (ta) ta.focus();
    }
  }

  // Mic button: start/stop speech-to-text directly, transcript goes into the
  // message box. No separate recording bar.
  function toggleVoiceDictation(btn) {
    if (window.__voiceRecorder) {
      try { window.__voiceRecorder.stop(); } catch (e) {}
      return; // onend clears state and restores the button
    }
    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      toast('Voice input needs Chrome (speech recognition is not available in this browser)');
      return;
    }
    if (!window.isSecureContext) {
      toast('Voice input needs a secure page (https or localhost)');
      return;
    }
    var rec = new SR();
    rec.lang = 'en-US';
    rec.interimResults = true;
    rec.continuous = true;
    rec.maxAlternatives = 1;
    var finalText = '';
    var insertedLen = 0;
    function restoreBtn() {
      if (window.__voiceRecorder === rec) window.__voiceRecorder = null;
      if (btn) {
        btn.classList.remove('voice-listening');
        btn.removeAttribute('aria-pressed');
        btn.style.color = '';
        btn.title = 'Voice message';
      }
    }
    rec.onresult = function (ev) {
      var interim = '';
      for (var i = ev.resultIndex; i < ev.results.length; i++) {
        if (ev.results[i].isFinal) finalText += ev.results[i][0].transcript;
        else interim += ev.results[i][0].transcript;
      }
      var ta = $('msgInput');
      if (ta) {
        // replace whatever interim text was previously inserted
        var cur = ta.value;
        var base = insertedLen ? cur.slice(0, cur.length - insertedLen) : cur;
        var text = finalText + interim;
        ta.value = base + text;
        insertedLen = text.length;
        ta.dispatchEvent(new Event('input', { bubbles: true }));
      }
    };
    rec.onend = function () {
      restoreBtn();
      if (finalText.trim()) toast('Transcript in the message box — press Enter to send');
    };
    rec.onerror = function (ev) {
      restoreBtn();
      var msg = {
        'not-allowed': 'Microphone permission was denied — allow mic access for this site, then tap the mic again',
        'service-not-allowed': 'Voice service blocked — check browser/site permissions, then try again',
        'audio-capture': 'No microphone found or it is in use by another app',
        'network': 'Voice recognition needs internet access — check your connection',
        'no-speech': 'No speech heard — tap the mic and speak',
        'aborted': 'Voice input stopped'
      }[ev.error] || ('Voice input failed (' + (ev.error || 'error') + ')');
      toast(msg);
    };
    window.__voiceRecorder = rec;
    if (btn) {
      btn.classList.add('voice-listening');
      btn.setAttribute('aria-pressed', 'true');
      btn.style.color = '#b23a2e';
      btn.title = 'Listening… tap again to stop';
    }
    try {
      rec.start();
    } catch (e) {
      restoreBtn();
      toast('Could not start voice input: ' + e.message);
    }
  }

  function wireComposerTools() {
    var input = $('msgInput');
    if (!input) return;
    buildComposerPopovers();

    function bindTool(label, fn) {
      var btn = document.querySelector('.tool-btn[aria-label="' + label + '"]');
      if (!btn) return;
      btn.dataset.liveHandled = '1';
      btn.addEventListener('click', function (e) {
        e.preventDefault(); e.stopPropagation();
        fn(btn);
      }, true);
    }

    bindTool('Mention', function () { toggleComposerPopover('mentionPopover'); });
    bindTool('Emoji', function () { toggleComposerPopover('emojiPopover'); });
    bindTool('Formatting', function () { toggleComposerPopover('fmtPopover'); });
    bindTool('Voice message', function (btn) { toggleVoiceDictation(btn); });

    var attach = document.querySelector('.tool-btn[aria-label="Attach file"]');
    if (attach) {
      attach.dataset.liveHandled = '1';
      attach.addEventListener('click', function (e) {
        e.preventDefault(); e.stopPropagation();
        if (!state.online) { toast('Backend offline — cannot attach files'); return; }
        var picker = document.createElement('input');
        picker.type = 'file';
        picker.multiple = true;
        picker.hidden = true;
        document.body.appendChild(picker);
        picker.addEventListener('change', function () {
          var files = Array.prototype.slice.call(picker.files || []);
          files.forEach(function (file) {
            API.uploadDocument(state.workspace.id, file, {})
              .then(function (doc) {
                toast('Attached "' + (doc.title || file.name) + '" to Company Brain');
                loadFiles();
              })
              .catch(function (err) { toast('Upload failed: ' + err.message); });
          });
          picker.remove();
        });
        picker.click();
      }, true);
    }

    input.addEventListener('input', function () {
      var pos = input.selectionStart == null ? input.value.length : input.selectionStart;
      var before = input.value.slice(0, pos);
      if (!/@everyone\b/i.test(input.value)) everyoneScope = null;
      if (/(^|\s)@$/.test(before) && state.online) {
        closeComposerPopovers();
        openMentionPopover();
      }
    });

    document.addEventListener('click', function (e) {
      var composer = $('composer');
      if (composer && !composer.contains(e.target)) closeComposerPopovers();
    });
  }

  // ---------------- global search (topbar + channel head + calendar) ----------------

  function ensureSearchOverlay() {
    var backdrop = $('searchBackdrop');
    if (backdrop) return backdrop;
    backdrop = document.createElement('div');
    backdrop.id = 'searchBackdrop';
    backdrop.className = 'modal-backdrop';
    backdrop.hidden = true;
    backdrop.innerHTML =
      '<div class="modal-card" role="dialog" aria-modal="true" aria-labelledby="searchTitle" style="max-width:560px;width:min(92vw,560px)">' +
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px">' +
          '<h2 id="searchTitle" style="font-size:19px">Search messages</h2>' +
          '<button type="button" class="icon-btn" id="searchClose" aria-label="Close search">' +
            '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>' +
          '</button>' +
        '</div>' +
        '<label style="display:block;font-size:13px;font-weight:600;margin-bottom:6px" for="globalSearchInput">Search in this workspace</label>' +
        '<input type="search" id="globalSearchInput" placeholder="Type to search messages…" autocomplete="off" style="width:100%;height:42px;border:1px solid #dfe3ea;border-radius:11px;padding:0 14px;font:inherit;font-size:15px" />' +
        '<p style="font-size:12.5px;color:#6b7382;margin:8px 2px 0">Matches message text in every channel and DM you belong to. Click a result to jump to it.</p>' +
        '<div id="searchResults" style="margin-top:14px;display:flex;flex-direction:column;gap:8px;max-height:46vh;overflow:auto"></div>' +
      '</div>';
    document.body.appendChild(backdrop);

    var input = $('globalSearchInput');
    var timer = null;
    input.addEventListener('input', function () {
      clearTimeout(timer);
      timer = setTimeout(function () { runGlobalSearch(input.value.trim()); }, 250);
    });
    $('searchClose').addEventListener('click', closeGlobalSearch);
    backdrop.addEventListener('click', function (e) { if (e.target === backdrop) closeGlobalSearch(); });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !backdrop.hidden) closeGlobalSearch();
    });
    return backdrop;
  }

  function closeGlobalSearch() {
    var b = $('searchBackdrop');
    if (b) b.hidden = true;
  }

  function openGlobalSearch() {
    if (!state.online) { toast('Backend offline — search needs a connection'); return; }
    var backdrop = ensureSearchOverlay();
    backdrop.hidden = false;
    var input = $('globalSearchInput');
    if (input) { input.focus(); input.select(); }
  }

  function highlightMessage(id) {
    var row = document.querySelector('[data-message-id="' + id + '"]');
    if (!row) return;
    row.scrollIntoView({ behavior: 'smooth', block: 'center' });
    row.style.transition = 'background .3s';
    row.style.background = 'rgba(124,92,255,.18)';
    setTimeout(function () { row.style.background = ''; }, 1600);
  }

  function runGlobalSearch(q) {
    var box = $('searchResults');
    if (!box) return;
    box.innerHTML = '';
    if (!q) return;
    var needle = q.toLowerCase();
    var convIds = [];
    var seen = {};
    (state.channels || []).concat(state.conversations || []).forEach(function (c) {
      if (c && c.id && !seen[c.id]) { seen[c.id] = true; convIds.push({ id: c.id, name: c.name || 'Direct message' }); }
    });
    if (state.activeChannelId && !seen[state.activeChannelId]) {
      convIds.unshift({ id: state.activeChannelId, name: currentChannelName() || 'Channel' });
    }

    function renderHit(convName, m) {
      var row = document.createElement('button');
      row.type = 'button';
      row.style.cssText = 'display:flex;gap:10px;width:100%;text-align:left;background:#f7f8fa;border:1px solid #eceef1;border-radius:11px;padding:10px 12px;cursor:pointer;font:inherit;color:inherit';
      var av = document.createElement('span');
      av.textContent = initials(displayName(m.author_id));
      av.style.cssText = 'display:grid;place-items:center;width:32px;height:32px;border-radius:50%;flex:none;background:#eceef1;font-weight:700;font-size:12px';
      var text = document.createElement('span');
      text.style.cssText = 'min-width:0';
      var head = document.createElement('span');
      head.textContent = displayName(m.author_id) + ' · ' + fmtTime(m.created_at) + ' · #' + convName;
      head.style.cssText = 'display:block;font-size:12px;color:#6b7382';
      var body = document.createElement('span');
      body.textContent = m.body || '';
      body.style.cssText = 'display:block;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
      text.appendChild(head); text.appendChild(body);
      row.appendChild(av); row.appendChild(text);
      row.addEventListener('click', function () {
        closeGlobalSearch();
        if (state.activeChannelId !== m.conversation_id) {
          var conv = (state.channels || []).filter(function (c) { return c.id === m.conversation_id; })[0];
          if (conv) openChannel(conv.id);
          else openConversation(m.conversation_id, convName);
          setTimeout(function () { highlightMessage(m.id); }, 350);
        } else {
          highlightMessage(m.id);
        }
      });
      box.appendChild(row);
    }

    var pending = convIds.length;
    if (!pending) {
      var none = el('div', '', 'No channels to search yet.');
      none.style.cssText = 'font-size:13.5px;color:#6b7382;padding:6px 2px';
      box.appendChild(none);
      return;
    }
    var hits = 0;
    convIds.forEach(function (conv) {
      API.listMessages(state.workspace.id, conv.id, { limit: 100 }).then(function (msgs) {
        (msgs || []).forEach(function (m) {
          if ((m.body || '').toLowerCase().indexOf(needle) !== -1) { hits++; renderHit(conv.name, m); }
        });
      }).catch(function () {}).then(function () {
        pending--;
        if (pending === 0 && hits === 0) {
          var miss = el('div', '', 'No messages match "' + q + '".');
          miss.style.cssText = 'font-size:13.5px;color:#6b7382;padding:6px 2px';
          box.appendChild(miss);
        }
      });
    });
  }

  function wireGlobalSearch() {
    window.__openGlobalSearch = openGlobalSearch;
    document.querySelectorAll('button[aria-label="Search"], button[aria-label="Search in channel"], button[aria-label="Search calendar"]').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.preventDefault(); e.stopPropagation();
        openGlobalSearch();
      }, true);
    });
  }

  function wireChannelCreate() {
    var form = $('channelForm');
    if (!form) return;
    form.addEventListener('submit', function (e) {
      var nameEl = $('channelName');
      var name = nameEl ? nameEl.value.trim() : '';
      if (!name || !state.online) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      var descEl = $('channelDesc');
      var visBtn = document.querySelector('#visibilityGroup .seg-btn.active');
      var visibility = visBtn ? String(visBtn.getAttribute('data-value') || 'Public').toLowerCase() : 'public';
      if (visibility !== 'private' && visibility !== 'public') visibility = 'public';
      API.createChannel(state.workspace.id, {
        name: name,
        description: descEl ? descEl.value.trim() : '',
        visibility: visibility,
      }).then(function (ch) {
        toast('Channel "' + ch.name + '" created (' + visibility + ')');
        form.reset();
        ['typeGroup', 'visibilityGroup'].forEach(function (gid) {
          var g = $(gid);
          if (g) g.querySelectorAll('.seg-btn').forEach(function (b, i) { b.classList.toggle('active', i === 0); });
        });
        var backdrop = $('channelModalBackdrop');
        if (backdrop) backdrop.hidden = true;
        // Mention-tagging must work immediately: link every workspace
        // agent to the new channel (mention mode). Best-effort — the
        // backend router also honours explicit @mentions without a link.
        var linkAll = (state.agents || []).map(function (a) {
          return API.linkAgent(state.workspace.id, ch.id, { agent_id: a.id, respond_mode: 'mention' }).catch(function () { return null; });
        });
        Promise.all(linkAll).then(function () {
          return loadChannels();
        }).then(function () {
          openChannel(ch.id);
          if (state.agents && state.agents.length) {
            toast('Channel "' + ch.name + '" created — @mention any agent to tag it');
          }
        });
      }).catch(function (err) {
        toast('Could not create channel: ' + err.message);
      });
    }, true);
  }

  function openAgentViewLive() {
    // Live-owned open (Create menu Agent item, Your-agents "New agent",
    // members modal "Create an agent"): show the page exactly like app.js,
    // and record it in nav history. app.js's own openAgentView is also
    // called afterwards (blank prepare; harmless) — this makes the page
    // appear even if app.js failed to load for any reason.
    ['channelView', 'brainView', 'calView'].forEach(function (id) {
      var elx = $(id);
      if (elx) elx.hidden = true;
    });
    var view = $('agentView');
    if (view) view.hidden = false;
    if (typeof navPush === 'function') navPush({ type: 'view', id: 'agentView' });
    var nameEl = $('agentName');
    if (nameEl) { try { nameEl.focus(); } catch (e) {} }
  }

  function wireAgentCreate() {
    var form = $('agentForm');
    var btn = $('agentCreateBtn') || (form ? form.querySelector('[type="submit"]') : null);
    var handler = function (e) {
      var nameEl = $('agentName');
      var jobEl = $('agentJob');
      var name = nameEl ? nameEl.value.trim() : '';
      var job = jobEl ? jobEl.value.trim() : '';
      if (!name) {
        if (nameEl) { nameEl.classList.add('error'); nameEl.focus(); }
        toast('Give your agent a name to continue');
        return;
      }
      if (!job) {
        if (jobEl) { jobEl.classList.add('error'); jobEl.focus(); }
        toast('Choose a primary job to continue');
        return;
      }
      if (!state.online) { toast('Backend offline — cannot create agent'); return; }
      e.preventDefault();
      e.stopImmediatePropagation();
      var instructionsEl = $('agentInstructions');
      var modeEl = document.querySelector('input[name="agentMode"]:checked');
      var payload = {
        name: name,
        description: job,
        system_prompt: (instructionsEl && instructionsEl.value.trim())
          ? instructionsEl.value.trim()
          : 'You are ' + name + ', a helpful workspace agent. Primary job: ' + job,
        tools: [],
        is_active: true,
      };
      // The character and colour picked in the create view are the agent's
      // profile; without them every agent falls back to "blob" + default.
      var picker = window.AgentArenaPicker;
      if (picker) {
        if (picker.character()) payload.character = picker.character();
        if (picker.color()) payload.profile_color = picker.color();
      }
      if (modeEl && modeEl.value === 'Auto') payload.respond_mode = 'always';
      API.createAgent(state.workspace.id, payload).then(function (agent) {
        toast('Agent "' + agent.name + '" created');
        loadAgents();
        var view = $('agentView');
        if (view) view.hidden = true;
        var channelView = $('channelView');
        if (channelView) channelView.hidden = false;
        socksRefresh();
      }).catch(function (err) { toast('Could not create agent: ' + err.message); });
    };
    if (btn) btn.addEventListener('click', handler, true);
    if (form) form.addEventListener('submit', handler, true);
  }

  function socksRefresh() { /* placeholder for future live refresh hooks */ }

  function wireTaskCreate() {
    var form = $('taskForm');
    if (!form) return;
    form.addEventListener('submit', function (e) {
      var nameEl = $('taskNameInput');
      var title = nameEl ? nameEl.value.trim() : '';
      if (!title || !state.online) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      var sel = $('taskAgentSelect');
      var agentId = sel ? sel.value : '';
      var payload = { title: title, project_id: null };
      if (agentId) {
        // Tasks assign to users; agent system users count, plain agent id does not.
        var agent = state.agents.filter(function (a) { return a.id === agentId; })[0];
        if (agent && agent.system_user_id) payload.assignee_id = agent.system_user_id;
      }
      API.createTask(state.workspace.id, payload).then(function () {
        toast('Task added — "' + title + '"');
        if (nameEl) nameEl.value = '';
        form.hidden = true;
        loadTasks();
      }).catch(function (err) {
        // Fall back to an agent invocation so "@agent + task" still works
        // when no project/assignee path applies.
        toast('Could not create task: ' + err.message);
      });
    }, true);
  }

  // ---- Meeting digest (agent schedules) ----
  // A digest is a durable schedule row: an agent reads the calendar window on
  // an interval and posts meeting notes into a channel. Nothing is shown as
  // running unless the backend really created the run.
  var digestState = { schedules: [], loaded: false };

  function digestIntervalLabel(seconds) {
    var s = Number(seconds) || 3600;
    if (s >= 604800) return 'every week';
    if (s >= 86400) return s > 86400 ? 'every ' + Math.round(s / 86400) + ' days' : 'every day';
    if (s >= 3600) return s > 3600 ? 'every ' + Math.round(s / 3600) + ' hours' : 'every hour';
    return 'every ' + Math.max(1, Math.round(s / 60)) + ' min';
  }

  // The backend computes the human text and the next firing; the browser
  // only shows them, so "every morning at 9" stays correct across DST.
  function digestScheduleLabel(s) {
    if (s.schedule_text) return s.schedule_text;
    return digestIntervalLabel(s.interval_seconds);
  }

  function digestNextRun(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    return ' · next ' + d.toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });
  }

  function syncDigestMode() {
    var modeEl = $('digestWhenSelect');
    var mode = modeEl ? modeEl.value : 'cron';
    ['digestCronField', 'digestTzField', 'digestWindowField'].forEach(function (id) {
      var elx = $(id);
      if (elx) elx.hidden = mode !== 'cron';
    });
    var interval = $('digestIntervalField');
    if (interval) interval.hidden = mode !== 'interval';
  }

  function fillDigestHours() {
    var start = $('digestHourStartSelect');
    var end = $('digestHourEndSelect');
    if (!start || !end || start.options.length > 1) return;
    for (var h = 0; h < 24; h++) {
      var label = (h < 10 ? '0' : '') + h + ':00';
      var os = document.createElement('option');
      os.value = String(h);
      os.textContent = label;
      start.appendChild(os);
      var oe = document.createElement('option');
      oe.value = String(h + 1);
      oe.textContent = (h + 1 < 10 ? '0' : '') + (h + 1) + ':00';
      end.appendChild(oe);
    }
  }

  function digestWhen(iso) {
    if (!iso) return 'not run yet';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return 'not run yet';
    var diff = Math.round((Date.now() - d.getTime()) / 60000);
    if (diff < 1) return 'just now';
    if (diff < 60) return diff + ' min ago';
    if (diff < 1440) return Math.round(diff / 60) + ' h ago';
    return d.toLocaleDateString();
  }

  function loadSchedules() {
    if (!state.workspace) return Promise.resolve();
    return API.listSchedules(state.workspace.id).then(function (rows) {
      digestState.schedules = rows || [];
      digestState.loaded = true;
      renderDigest();
      return rows;
    }).catch(function () {
      digestState.schedules = [];
      digestState.loaded = true;
      renderDigest();
    });
  }

  function renderDigest() {
    var list = $('digestList');
    if (!list) return;
    list.innerHTML = '';
    var rows = digestState.schedules || [];
    var emptyEl = $('digestEmpty');
    if (emptyEl) emptyEl.hidden = rows.length > 0 || !digestState.loaded;
    var canManage = String(membershipRole() || '').toLowerCase() === 'manager';
    var newBtn = $('newDigestBtn');
    if (newBtn) newBtn.hidden = !canManage;
    rows.forEach(function (s) {
      var agent = state.agents.filter(function (a) { return a.id === s.agent_id; })[0];
      var ch = state.channels.filter(function (c) { return c.id === s.conversation_id; })[0];
      var card = el('div', 'digest-card' + (s.is_enabled ? '' : ' is-paused'));
      var top = el('div', 'digest-card-top');
      var title = el('div', 'digest-card-title', s.name || 'Meeting notes');
      top.appendChild(title);
      var pill = el('span', 'digest-pill', s.is_enabled ? 'Active' : 'Paused');
      if (!s.is_enabled) pill.classList.add('off');
      top.appendChild(pill);
      card.appendChild(top);
      var meta = el('div', 'digest-card-meta');
      meta.textContent = (agent ? agent.name : 'Agent') +
        (ch ? ' posts in #' + ch.name : ' posts no reply') +
        ' · ' + digestScheduleLabel(s) + digestNextRun(s.next_run_at) +
        ' · last run ' + digestWhen(s.last_run_at);
      card.appendChild(meta);
      var actions = el('div', 'digest-card-actions');
      if (canManage) {
        var runBtn = el('button', 'digest-btn', 'Run now');
        runBtn.type = 'button';
        runBtn.addEventListener('click', function () {
          runBtn.disabled = true;
          API.runScheduleNow(state.workspace.id, s.id).then(function () {
            toast('Digest started');
            setTimeout(loadSchedules, 800);
          }).catch(function (err) {
            toast('Could not run: ' + err.message);
            runBtn.disabled = false;
          });
        });
        actions.appendChild(runBtn);
        var toggleBtn = el('button', 'digest-btn', s.is_enabled ? 'Pause' : 'Resume');
        toggleBtn.type = 'button';
        toggleBtn.addEventListener('click', function () {
          API.updateSchedule(state.workspace.id, s.id, { is_enabled: !s.is_enabled }).then(loadSchedules)
            .catch(function (err) { toast('Could not update: ' + err.message); });
        });
        actions.appendChild(toggleBtn);
        var delBtn = el('button', 'digest-btn danger', 'Delete');
        delBtn.type = 'button';
        delBtn.addEventListener('click', function () {
          API.deleteSchedule(state.workspace.id, s.id).then(loadSchedules)
            .catch(function (err) { toast('Could not delete: ' + err.message); });
        });
        actions.appendChild(delBtn);
      }
      card.appendChild(actions);
      list.appendChild(card);
    });
  }

  function fillDigestSelects() {
    var agentSel = $('digestAgentSelect');
    if (agentSel) {
      agentSel.innerHTML = '';
      (state.agents || []).filter(function (a) { return a.is_active !== false; }).forEach(function (a) {
        var o = document.createElement('option');
        o.value = a.id;
        o.textContent = a.name;
        agentSel.appendChild(o);
      });
    }
    var chSel = $('digestChannelSelect');
    if (chSel) {
      chSel.innerHTML = '';
      (state.channels || []).forEach(function (c) {
        var o = document.createElement('option');
        o.value = c.id;
        o.textContent = '#' + c.name;
        chSel.appendChild(o);
      });
    }
  }

  function wireDigest() {
    var newBtn = $('newDigestBtn');
    var form = $('digestForm');
    var cancel = $('digestFormCancel');
    var whenSel = $('digestWhenSelect');
    if (whenSel) whenSel.addEventListener('change', syncDigestMode);
    if (newBtn && form) {
      newBtn.addEventListener('click', function () {
        form.hidden = !form.hidden;
        if (!form.hidden) {
          fillDigestSelects();
          fillDigestHours();
          syncDigestMode();
          var nameEl = $('digestNameInput');
          if (nameEl) nameEl.focus();
        }
      }, true);
    }
    if (cancel && form) cancel.addEventListener('click', function () { form.hidden = true; });
    if (form) {
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        if (!state.online) { toast('Not connected to the backend'); return; }
        var agentSel = $('digestAgentSelect');
        var chSel = $('digestChannelSelect');
        var agentId = agentSel ? agentSel.value : '';
        if (!agentId) { toast('Create an agent first'); return; }
        var mode = whenSel ? whenSel.value : 'cron';
        var payload = {
          agent_id: agentId,
          conversation_id: chSel && chSel.value ? chSel.value : null,
          name: ($('digestNameInput') ? $('digestNameInput').value.trim() : '') || 'Meeting notes',
          kind: 'meeting_notes',
          prompt: ($('digestPromptInput') ? $('digestPromptInput').value.trim() : ''),
          window_hours_after: parseInt($('digestWindowSelect') ? $('digestWindowSelect').value : '24', 10),
        };
        if (mode === 'cron') {
          var cron = ($('digestCronInput') ? $('digestCronInput').value.trim() : '');
          if (!cron) { toast('Enter a cron expression, e.g. 0 9 * * 1-5'); return; }
          payload.cron_expression = cron;
          payload.timezone_name = ($('digestTzInput') ? $('digestTzInput').value.trim() : '');
          var hStart = $('digestHourStartSelect') ? $('digestHourStartSelect').value : '';
          var hEnd = $('digestHourEndSelect') ? $('digestHourEndSelect').value : '';
          if (hStart !== '') payload.window_start_hour = parseInt(hStart, 10);
          if (hEnd !== '') payload.window_end_hour = parseInt(hEnd, 10);
        } else {
          payload.cron_expression = '';
          payload.interval_seconds = parseInt($('digestIntervalSelect') ? $('digestIntervalSelect').value : '86400', 10);
        }
        API.createSchedule(state.workspace.id, payload).then(function () {
          toast('Digest created');
          form.hidden = true;
          loadSchedules();
        }).catch(function (err) { toast('Could not create digest: ' + err.message); });
      });
    }
  }

  // ---- Inbox: read the connected mailbox inside the app ----
  // The mailbox is whatever Outlook/Gmail account the workspace connected.
  // No connection is reported honestly; nothing is faked.
  var inboxState = { folders: [], account: '', mailbox: '', folderId: '', query: '', threads: [], activeId: null, loaded: false };

  function inboxFolderName(id) {
    var f = (inboxState.folders || []).filter(function (x) { return x.id === id; })[0];
    return f ? f.name : 'Inbox';
  }

  function openInbox() {
    ['channelView', 'agentView', 'brainView', 'calView', 'settingsView'].forEach(function (id) {
      var elx = $(id);
      if (elx) elx.hidden = true;
    });
    var view = $('inboxView');
    if (view) view.hidden = false;
    navPush({ type: 'view', id: 'inboxView' });
    if (inboxState.loaded) {
      renderInboxFolders();
      renderInboxThreads();
    } else {
      loadInbox();
    }
  }

  function closeInbox() {
    var view = $('inboxView');
    if (view) view.hidden = true;
    var ch = $('channelView');
    if (ch) ch.hidden = false;
  }

  function loadInbox() {
    if (!state.workspace) return Promise.resolve();
    var list = $('inboxList');
    if (list) list.innerHTML = '<div class="inbox-note">Loading mail…</div>';
    return API.mailFolders(state.workspace.id).then(function (res) {
      inboxState.folders = res.folders || [];
      inboxState.account = res.account || '';
      inboxState.mailbox = res.mailbox || '';
      inboxState.loaded = true;
      var acc = $('inboxAccount');
      if (acc) acc.textContent = (inboxState.account || inboxState.mailbox) ? (inboxState.account || inboxState.mailbox) : '';
      if (!inboxState.folderId && inboxState.folders.length) inboxState.folderId = inboxState.folders[0].id;
      renderInboxFolders();
      return loadInboxThreads();
    }).catch(function (err) {
      inboxState.loaded = true;
      renderInboxFolders();
      var list2 = $('inboxList');
      if (list2) {
        list2.innerHTML = '';
        var note = el('div', 'inbox-note inbox-note-err');
        note.textContent = err.message || 'Could not load mail';
        list2.appendChild(note);
        if (/connect/i.test(err.message || '')) {
          var link = el('button', 'digest-btn', 'Open Integrations');
          link.type = 'button';
          link.addEventListener('click', function () { closeInbox(); openSettings(); });
          list2.appendChild(link);
        }
      }
    });
  }

  function loadInboxThreads() {
    if (!state.workspace) return Promise.resolve();
    var opts = { limit: 25 };
    if (inboxState.query) opts.query = inboxState.query;
    else if (inboxState.folderId) opts.folder_id = inboxState.folderId;
    return API.mailThreads(state.workspace.id, opts).then(function (res) {
      inboxState.threads = res.threads || [];
      renderInboxThreads();
    }).catch(function (err) {
      inboxState.threads = [];
      renderInboxThreads();
      toast('Could not load messages: ' + err.message);
    });
  }

  function renderInboxFolders() {
    var wrap = $('inboxFolders');
    if (!wrap) return;
    wrap.innerHTML = '';
    (inboxState.folders || []).forEach(function (f) {
      var btn = el('button', 'inbox-folder' + (f.id === inboxState.folderId && !inboxState.query ? ' active' : ''));
      btn.type = 'button';
      var name = el('span', 'inbox-folder-name', f.name);
      btn.appendChild(name);
      if (f.unread) {
        var badge = el('span', 'inbox-folder-badge', String(f.unread));
        btn.appendChild(badge);
      }
      btn.addEventListener('click', function () {
        inboxState.folderId = f.id;
        inboxState.query = '';
        var s = $('inboxSearch');
        if (s) s.value = '';
        renderInboxFolders();
        loadInboxThreads();
      });
      wrap.appendChild(btn);
    });
  }

  function inboxWhen(value) {
    if (!value) return '';
    var d = new Date(value);
    if (isNaN(d.getTime())) return value;
    var diff = Math.round((Date.now() - d.getTime()) / 60000);
    if (diff < 1) return 'now';
    if (diff < 60) return diff + 'm';
    if (diff < 1440) return Math.round(diff / 60) + 'h';
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }

  function renderInboxThreads() {
    var list = $('inboxList');
    if (!list) return;
    list.innerHTML = '';
    var head = $('inboxListHead');
    if (head) head.textContent = inboxState.query ? 'Results for "' + inboxState.query + '"' : inboxFolderName(inboxState.folderId);
    if (!inboxState.threads.length) {
      list.appendChild(el('div', 'inbox-note', 'No messages here.'));
      return;
    }
    inboxState.threads.forEach(function (t) {
      var row = el('button', 'inbox-row' + (t.unread ? ' unread' : '') + (t.id === inboxState.activeId ? ' active' : ''));
      row.type = 'button';
      var top = el('div', 'inbox-row-top');
      top.appendChild(el('span', 'inbox-row-from', t.from_name || t.from || 'Unknown sender'));
      top.appendChild(el('span', 'inbox-row-when', inboxWhen(t.received)));
      row.appendChild(top);
      row.appendChild(el('div', 'inbox-row-subject', t.subject || '(no subject)'));
      row.appendChild(el('div', 'inbox-row-preview', t.preview || ''));
      if (t.count > 1) row.appendChild(el('span', 'inbox-row-count', String(t.count)));
      row.addEventListener('click', function () { openInboxMessage(t.id); });
      list.appendChild(row);
    });
  }

  function openInboxMessage(id) {
    if (!id) return;
    inboxState.activeId = id;
    renderInboxThreads();
    var card = $('inboxReaderCard');
    var empty = $('inboxReaderEmpty');
    if (card) {
      card.hidden = false;
      card.innerHTML = '<div class="inbox-note">Loading message…</div>';
    }
    if (empty) empty.hidden = true;
    API.mailMessage(state.workspace.id, id).then(function (m) {
      renderInboxMessage(m);
      if (m.unread) {
        API.markMailRead(state.workspace.id, id).then(function () {
          inboxState.folders.forEach(function (f) { if (f.unread > 0) f.unread -= 1; });
          renderInboxFolders();
        }).catch(function () {});
      }
    }).catch(function (err) {
      if (card) card.innerHTML = '';
      if (card) card.appendChild(el('div', 'inbox-note inbox-note-err', err.message || 'Could not load the message'));
    });
  }

  function renderInboxMessage(m) {
    var card = $('inboxReaderCard');
    if (!card) return;
    card.innerHTML = '';
    var head = el('div', 'inbox-read-head');
    head.appendChild(el('h3', 'inbox-read-subject', m.subject || '(no subject)'));
    var meta = el('div', 'inbox-read-meta');
    meta.textContent = (m.from_name ? m.from_name + ' <' + m.from + '>' : m.from || '') +
      (m.to && m.to.length ? ' · to ' + m.to.join(', ') : '') +
      (m.received ? ' · ' + m.received : '');
    head.appendChild(meta);
    card.appendChild(head);

    var thread = (m.thread || []).filter(function (x) { return x.id && x.id !== m.id; });
    if (thread.length) {
      var tWrap = el('div', 'inbox-thread');
      tWrap.appendChild(el('div', 'inbox-thread-label', 'Also in this thread (' + thread.length + ')'));
      thread.forEach(function (x) {
        var item = el('button', 'inbox-thread-item');
        item.type = 'button';
        item.appendChild(el('span', 'inbox-thread-from', x.from || ''));
        item.appendChild(el('span', 'inbox-thread-preview', x.preview || ''));
        item.addEventListener('click', function () { openInboxMessage(x.id); });
        tWrap.appendChild(item);
      });
      card.appendChild(tWrap);
    }

    if (m.body_type === 'html') {
      var frame = document.createElement('iframe');
      frame.className = 'inbox-body-frame';
      frame.setAttribute('sandbox', '');
      frame.setAttribute('title', 'Message body');
      card.appendChild(frame);
      frame.srcdoc = m.body_text || '';
    } else {
      card.appendChild(el('pre', 'inbox-body-text', m.body_text || '(empty message)'));
    }

    if (m.web_link) {
      var link = el('a', 'inbox-open-web', 'Open in mailbox');
      link.href = m.web_link;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      card.appendChild(link);
    }
  }

  function wireInbox() {
    var btn = $('inboxBtn');
    if (btn) btn.addEventListener('click', function () { openInbox(); }, true);
    var close = $('inboxCloseBtn');
    if (close) close.addEventListener('click', function () { closeInbox(); setTimeout(function () { navGo(-1); }, 0); });
    var refresh = $('inboxRefreshBtn');
    if (refresh) refresh.addEventListener('click', function () { loadInbox(); });
    var search = $('inboxSearch');
    if (search) {
      var timer = null;
      search.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(function () {
          inboxState.query = search.value.trim();
          loadInboxThreads();
        }, 350);
      });
    }
  }

  // ---------------- command palette (Ctrl/Cmd+K) ----------------
  // An inline panel at the top of the main panel, not a floating overlay:
  // it takes the top of the column and pushes nothing else around.
  var paletteState = { items: [], filtered: [], index: 0, open: false };

  function paletteStaticItems() {
    return [
      { group: 'Views', label: 'Channel chat', run: function () { showOnlyView('channelView'); } },
      { group: 'Views', label: 'Brain', run: function () { if ($('brainBtn')) $('brainBtn').click(); } },
      { group: 'Views', label: 'Mail inbox', run: function () { openInbox(); } },
      { group: 'Views', label: 'Calendar', run: function () { $('calendarBtn') && $('calendarBtn').click(); } },
      { group: 'Views', label: 'Settings and integrations', run: function () { openSettings(); } },
      { group: 'Views', label: 'Agents', run: function () { openAgentViewLive(); } },
    ];
  }

  function paletteItems() {
    var items = [];
    state.channels.forEach(function (ch) {
      items.push({
        group: 'Channels',
        label: '#' + (ch.name || 'Unnamed'),
        hint: 'Channel',
        run: function () { showOnlyView('channelView'); openChannel(ch.id); },
      });
    });
    (state.conversations || []).filter(function (c) { return c.kind === 'dm'; }).forEach(function (dm) {
      items.push({
        group: 'Direct messages',
        label: dm.name || 'Direct message',
        hint: 'DM',
        run: function () { showOnlyView('channelView'); openConversation(dm.id, dm.name); },
      });
    });
    state.agents.forEach(function (agent) {
      items.push({
        group: 'Agents',
        label: agent.name,
        hint: '@' + (agent.slug || ''),
        run: function () {
          showOnlyView('channelView');
          var input = $('msgInput');
          if (!input) return;
          var mention = '@' + (agent.slug || agent.name) + ' ';
          input.value = input.value ? input.value.replace(/\s*$/, ' ') + mention : mention;
          input.focus();
          try { input.setSelectionRange(input.value.length, input.value.length); } catch (e) {}
        },
      });
    });
    return items.concat(paletteStaticItems());
  }

  function filterPalette(query) {
    var q = String(query || '').trim().toLowerCase();
    var items = paletteState.items;
    if (!q) return items;
    return items.filter(function (it) {
      return (it.label + ' ' + it.group + ' ' + (it.hint || '')).toLowerCase().indexOf(q) >= 0;
    });
  }

  function renderPalette() {
    var list = $('paletteList');
    if (!list) return;
    list.innerHTML = '';
    var items = paletteState.filtered;
    if (!items.length) {
      list.appendChild(el('div', 'palette-empty', 'Nothing matches.'));
      return;
    }
    var lastGroup = null;
    items.forEach(function (it, i) {
      if (it.group !== lastGroup) {
        lastGroup = it.group;
        list.appendChild(el('div', 'palette-group', it.group));
      }
      var row = document.createElement('button');
      row.type = 'button';
      row.className = 'palette-row' + (i === paletteState.index ? ' active' : '');
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', i === paletteState.index ? 'true' : 'false');
      var label = el('span', 'palette-label', it.label);
      row.appendChild(label);
      if (it.hint) row.appendChild(el('span', 'palette-hint', it.hint));
      row.addEventListener('mouseenter', function () { paletteState.index = i; renderPalette(); });
      row.addEventListener('click', function () { runPaletteItem(i); });
      list.appendChild(row);
    });
    var active = list.querySelector('.palette-row.active');
    if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
  }

  function runPaletteItem(i) {
    var it = paletteState.filtered[i];
    closePalette();
    if (it) it.run();
  }

  function openPalette() {
    var box = $('commandPalette');
    var input = $('paletteInput');
    if (!box || !input) return;
    paletteState.items = paletteItems();
    paletteState.filtered = paletteState.items;
    paletteState.index = 0;
    paletteState.open = true;
    box.hidden = false;
    input.value = '';
    renderPalette();
    input.focus();
  }

  function closePalette() {
    var box = $('commandPalette');
    if (!box) return;
    paletteState.open = false;
    box.hidden = true;
  }

  function wirePalette() {
    var input = $('paletteInput');
    if (!input) return;
    input.addEventListener('input', function () {
      paletteState.filtered = filterPalette(input.value);
      paletteState.index = 0;
      renderPalette();
    });
    input.addEventListener('keydown', function (e) {
      var n = paletteState.filtered.length;
      if (e.key === 'ArrowDown') { e.preventDefault(); paletteState.index = n ? (paletteState.index + 1) % n : 0; renderPalette(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); paletteState.index = n ? (paletteState.index - 1 + n) % n : 0; renderPalette(); }
      else if (e.key === 'Enter') { e.preventDefault(); runPaletteItem(paletteState.index); }
      else if (e.key === 'Escape') { e.preventDefault(); closePalette(); }
    });
    document.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault();
        if (paletteState.open) closePalette(); else openPalette();
      } else if (e.key === 'Escape' && paletteState.open) {
        closePalette();
      }
    });
  }

  function wireFileUpload() {
    var input = $('filesInput');
    var btn = $('filesUploadBtn');
    if (!input) return;
    if (btn) btn.addEventListener('click', function () { if (state.online) input.click(); }, true);
    input.addEventListener('change', function () {
      if (!state.online) return;
      var files = Array.prototype.slice.call(input.files || []);
      files.forEach(function (file) {
        API.uploadDocument(state.workspace.id, file, {}).then(function (doc) {
          toast('Uploaded "' + (doc.title || file.name) + '" — processing...');
          loadFiles();
          setTimeout(loadFiles, 1500);
        }).catch(function (err) { toast('Upload failed: ' + err.message); });
      });
      input.value = '';
    });
  }

  function wireMembersOpen() {
    var btn = $('membersBtn');
    if (btn) btn.addEventListener('click', function () { setTimeout(refreshMembersModal, 0); setTimeout(refreshMembersModalLive, 10); }, true);
    var agentsBtn = $('agentsBtn');
    if (agentsBtn) agentsBtn.addEventListener('click', function () { renderYourAgentsLive(); }, true);
    var brainBtn = $('brainBtn');
    if (brainBtn) brainBtn.addEventListener('click', function () { loadBrain(); }, true);
  }

  // ---------------- company-policy store (Brain left tree) ----------------

  var policyOpen = false;

  function formatFileSize(bytes) {
    var n = Number(bytes) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(0) + ' KB';
    return (n / (1024 * 1024)).toFixed(1) + ' MB';
  }

  function policyStatusLabel(doc) {
    var status = String(doc.status || '');
    if (status === 'ready') return doc.error ? 'Stored · text not indexed' : 'Indexed';
    if (status === 'failed') return 'Failed';
    return 'Processing…';
  }

  function renderPolicyList(docs) {
    var list = $('policyList');
    var count = $('policyTreeCount');
    if (count) count.textContent = String(docs.length);
    if (!list) return;
    list.innerHTML = '';
    if (!docs.length) {
      var empty = document.createElement('div');
      empty.className = 'policy-empty';
      empty.textContent = 'No policy files yet. Upload the documents the assistant should answer from.';
      list.appendChild(empty);
      return;
    }
    docs.forEach(function (doc) {
      var item = document.createElement('div');
      item.className = 'policy-item';

      var main = document.createElement('div');
      main.className = 'policy-item-main';
      var name = document.createElement('div');
      name.className = 'policy-item-name';
      name.textContent = doc.title || doc.original_filename || 'Document';
      var meta = document.createElement('div');
      meta.className = 'policy-item-meta';
      meta.textContent = policyStatusLabel(doc) + ' · ' + formatFileSize(doc.size_bytes);
      main.appendChild(name);
      main.appendChild(meta);

      var del = document.createElement('button');
      del.type = 'button';
      del.className = 'policy-item-del';
      del.setAttribute('aria-label', 'Remove ' + (doc.title || doc.original_filename || 'document'));
      del.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>';
      del.addEventListener('click', function () {
        del.disabled = true;
        API.deleteDocument(state.workspace.id, doc.id).then(function () {
          return loadPolicyDocuments();
        }).catch(function (err) {
          del.disabled = false;
          if (typeof toast === 'function') toast(err.message || 'Could not remove the file');
        });
      });

      item.appendChild(main);
      item.appendChild(del);
      list.appendChild(item);
    });
  }

  function loadPolicyDocuments() {
    if (!state.workspace) return Promise.resolve([]);
    return API.listPolicyDocuments(state.workspace.id).then(function (docs) {
      renderPolicyList(docs || []);
      return docs || [];
    }).catch(function (err) {
      var list = $('policyList');
      if (list) {
        list.innerHTML = '';
        var box = document.createElement('div');
        box.className = 'policy-empty';
        box.textContent = err.message || 'Could not load the policy files.';
        list.appendChild(box);
      }
      return [];
    });
  }

  function setPolicyOpen(open) {
    policyOpen = !!open;
    var panel = $('policyPanel');
    var row = $('policyTreeRow');
    if (panel) panel.hidden = !policyOpen;
    if (row) row.setAttribute('aria-expanded', policyOpen ? 'true' : 'false');
    if (policyOpen) loadPolicyDocuments();
  }

  function wirePolicyStore() {
    var row = $('policyTreeRow');
    if (row) row.addEventListener('click', function () { setPolicyOpen(!policyOpen); });
    var close = $('policyClose');
    if (close) close.addEventListener('click', function () { setPolicyOpen(false); });

    var input = $('policyFileInput');
    var label = $('policyUploadLabel');
    if (input && label) {
      input.addEventListener('change', function () {
        var files = Array.prototype.slice.call(input.files || []);
        input.value = '';
        if (!files.length || !state.workspace) return;
        label.classList.add('busy');
        var chain = Promise.resolve();
        files.forEach(function (file) {
          chain = chain.then(function () {
            return API.uploadDocument(state.workspace.id, file, { scope: 'policy' }).catch(function (err) {
              if (typeof toast === 'function') toast((file.name || 'File') + ': ' + (err.message || 'upload failed'));
            });
          });
        });
        chain.then(function () {
          label.classList.remove('busy');
          loadPolicyDocuments();
        });
      });
    }
  }

  // ---------------- floating assistant chat (company policy) ----------------

  var subchatHistory = [];
  var subchatBusy = false;
  var subchatLoadedFor = null;

  function subchatResetBody() {
    var body = $('subchatBody');
    if (!body) return;
    body.innerHTML = '';
    var intro = document.createElement('div');
    intro.className = 'subchat-msg subchat-bot';
    intro.textContent = "Hi! Ask me about company policies, or upload policy documents in the Brain's Company policy folder.";
    body.appendChild(intro);
  }

  function subchatLoadSaved(wsId) {
    // The conversation is saved on the server per user; restore it on open.
    if (!wsId || subchatLoadedFor === wsId) return Promise.resolve();
    subchatLoadedFor = wsId;
    return API.assistantChatHistory(wsId).then(function (saved) {
      if (subchatLoadedFor !== wsId) return;
      subchatHistory = [];
      subchatResetBody();
      (saved || []).forEach(function (entry) {
        subchatAppend(entry.role, entry.content, entry.sources);
        subchatHistory.push({ role: entry.role, content: entry.content });
      });
      if (subchatHistory.length > 20) subchatHistory = subchatHistory.slice(-20);
    }).catch(function () { /* history is a convenience; chat still works */ });
  }

  function subchatClear() {
    if (subchatBusy) return;
    var wsId = state.workspace && state.workspace.id;
    subchatResetBody();
    subchatHistory = [];
    if (!wsId) return;
    API.clearAssistantChat(wsId).catch(function (err) {
      subchatAppend('error', err && err.message ? err.message : 'Could not clear the saved chat.');
    });
  }

  function subchatAppend(role, text, sources) {
    var body = $('subchatBody');
    if (!body) return null;
    var msg = document.createElement('div');
    msg.className = 'subchat-msg ' + (role === 'user' ? 'subchat-user' : role === 'error' ? 'subchat-err' : 'subchat-bot');
    if (text) {
      var textEl = document.createElement('span');
      textEl.className = 'subchat-text';
      textEl.textContent = text;
      msg.appendChild(textEl);
    }
    if (sources && sources.length) {
      var row = document.createElement('div');
      row.className = 'subchat-sources';
      sources.forEach(function (source) {
        var chip = document.createElement('span');
        chip.className = 'subchat-source';
        chip.title = source.document_title || '';
        chip.textContent = source.document_title || 'Document';
        row.appendChild(chip);
      });
      msg.appendChild(row);
    }
    body.appendChild(msg);
    body.scrollTop = body.scrollHeight;
    return msg;
  }

  function subchatAppendText(msg, text) {
    if (!msg || !text) return;
    var textEl = msg.querySelector('.subchat-text');
    if (!textEl) {
      textEl = document.createElement('span');
      textEl.className = 'subchat-text';
      msg.insertBefore(textEl, msg.firstChild);
    }
    textEl.textContent += text;
    var body = $('subchatBody');
    if (body) body.scrollTop = body.scrollHeight;
  }

  function subchatSetOpen(open) {
    var panel = $('subchat');
    var fab = $('subchatFab');
    if (panel) panel.hidden = !open;
    if (fab) fab.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      var input = $('subchatInput');
      if (input) { try { input.focus(); } catch (e) {} }
    }
  }

  function wireSubchat() {
    var fab = $('subchatFab');
    var close = $('subchatClose');
    var form = $('subchatForm');
    var input = $('subchatInput');
    var send = $('subchatSend');
    if (fab) fab.addEventListener('click', function () {
      var panel = $('subchat');
      var open = !panel || panel.hidden;
      subchatSetOpen(open);
      if (open && state.workspace) subchatLoadSaved(state.workspace.id);
    });
    var clear = $('subchatClear');
    if (clear) clear.addEventListener('click', subchatClear);
    if (close) close.addEventListener('click', function () { subchatSetOpen(false); });
    if (!form || !input) return;
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var text = input.value.trim();
      if (!text || subchatBusy) return;
      if (!state.workspace) {
        subchatAppend('error', 'No workspace is loaded yet. Open a workspace and try again.');
        return;
      }
      input.value = '';
      subchatBusy = true;
      if (send) send.disabled = true;
      subchatAppend('user', text);
      // The backend saves both turns; keep the local context in step.
      subchatHistory.push({ role: 'user', content: text });
      if (subchatHistory.length > 20) subchatHistory = subchatHistory.slice(-20);
      var bubble = subchatAppend('bot', '');
      if (bubble) bubble.classList.add('subchat-thinking');
      var sources = [];
      var answer = '';
      var failed = false;
      API.policyChatStream(state.workspace.id, text, subchatHistory, function (event) {
        if (!event) return;
        if (event.type === 'sources') {
          sources = event.sources || [];
        } else if (event.type === 'delta') {
          if (bubble) bubble.classList.remove('subchat-thinking');
          answer += event.text || '';
          subchatAppendText(bubble, event.text || '');
        } else if (event.type === 'done') {
          answer = event.answer || answer;
        } else if (event.type === 'error') {
          failed = true;
          if (bubble) { bubble.classList.remove('subchat-thinking'); bubble.remove(); bubble = null; }
          subchatAppend('error', event.message || 'The assistant could not answer.');
        }
      }).then(function () {
        if (failed || !bubble) return;
        bubble.classList.remove('subchat-thinking');
        if (sources.length) {
          var row = document.createElement('div');
          row.className = 'subchat-sources';
          sources.forEach(function (source) {
            var chip = document.createElement('span');
            chip.className = 'subchat-source';
            chip.title = source.document_title || '';
            chip.textContent = source.document_title || 'Document';
            row.appendChild(chip);
          });
          bubble.appendChild(row);
        }
        subchatHistory.push({ role: 'assistant', content: answer });
        if (subchatHistory.length > 20) subchatHistory = subchatHistory.slice(-20);
      }).catch(function (err) {
        if (bubble) { bubble.remove(); bubble = null; }
        subchatAppend('error', err && err.message ? err.message : 'The assistant could not answer.');
      }).then(function () {
        subchatBusy = false;
        if (send) send.disabled = false;
        input.focus();
      });
    });
  }

  // ---------------- bootstrap ----------------

  function seedDemoIfEmpty(wsId) {
    // Create a first channel + agent so a brand-new backend feels alive.
    // Only when the workspace truly has none; errors are non-fatal.
    return API.listChannels(wsId).then(function (channels) {
      if (channels && channels.length) return channels[0];
      return API.createChannel(wsId, { name: 'general', description: 'General workspace channel' })
        .then(function (ch) { return ch; })
        .catch(function () { return null; });
    });
  }

  function bootstrap() {
    // Auth guard: the backend is in JWT mode (email-code sign-in). Without a
    // stored token there is nothing to load — go to the login page first.
    var hasToken = false;
    try { hasToken = !!localStorage.getItem('aa.authToken'); } catch (e) {}
    if (!hasToken && !window.AGENTARENA_AUTH_TOKEN) {
      location.replace('login-page/index.html');
      return;
    }
    ensureBanner();
    // Returning from an OAuth connect: the backend redirects here with the
    // real outcome, so report it and open Settings on the integrations list.
    var params0 = new URLSearchParams(location.search);
    if (params0.get('provider') && params0.get('status')) {
      var okConn = params0.get('status') === 'connected';
      setTimeout(function () {
        toast(okConn
          ? params0.get('provider') + ' connected'
          : 'Could not connect ' + params0.get('provider') + ': ' + (params0.get('message') || 'unknown error'));
        openSettings();
      }, 600);
      history.replaceState(null, '', location.pathname);
    }
    wireNav();
    wireSend();
    wireFilePreview();
    wireComposerTools();
    wireGlobalSearch();
    wireChannelCreate();
    wireAgentCreate();
    wireTaskCreate();
    wireDigest();
    wireInbox();
    wirePalette();
    wireFileUpload();
    wireMembersOpen();
    wirePolicyStore();
    wireSubchat();
    wireCreateMenuLive();
    wireComputerLive();
    wireWorkBoard();
    wireThread();
    wireProfileMenu();
    wireNotifications();

    setOfflineBanner('Connecting to backend at ' + API.base + ' …');
    API.health().then(function () {
      hideBanner();
      // Login page redirects here with ?workspace=<id>; honor it over the saved id.
      var params = new URLSearchParams(location.search);
      var fromUrl = params.get('workspace');
      if (fromUrl) API.setWorkspace(fromUrl);
      var savedId = API.getWorkspace();
      var load = savedId ? API.getWorkspaceById(savedId).catch(function () { return null; }) : Promise.resolve(null);
      return load.then(function (ws) {
        if (ws && ws.id) return ws;
        return API.listWorkspaces().then(function (list) {
          if (list && list.length) return list[0];
          return API.createWorkspace('happy');
        });
      });
    }).then(function (ws) {
      if (!ws) throw new Error('No workspace available');
      state.online = true;
      applyWorkspace(ws);
      return loadMembers()
        .then(function () { return loadAgents(); })
        .then(function () { return loadComputerStatus(); })
        .then(function () { return loadAgentComputer(); })
        .then(function () { return seedDemoIfEmpty(ws.id); })
        .then(function () { return loadChannels(); })
        .then(function () { return loadConversations(); })
        .then(function () {
          if (state.channels.length) openChannel(state.channels[0].id);
          loadTasks();
          loadFiles();
          toast('Connected — workspace "' + ws.name + '"');
        });
    }).catch(function (err) {
      setOfflineBanner('Backend offline at ' + API.base + '. Start it with: cd backend && uvicorn app.main:app --port 8000 — showing demo content meanwhile. (' + err.message + ')');
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrap);
  } else {
    bootstrap();
  }

  // ---------------- topbar back / forward ----------------
  // The page is a single-page app with full-screen views (channel, agent,
  // brain, calendar) plus the board editor and computer panel overlays.
  // History = channel visits + view opens, so Back/Forward behave like a
  // real app instead of dead buttons.
  var navHistory = [];   // entries: {type:'channel', id, name} | {type:'view', id}
  var navIndex = -1;
  var navApplying = false;

  function currentTopView() {
    var views = ['agentView', 'brainView', 'calView', 'settingsView', 'inboxView'];
    for (var i = 0; i < views.length; i++) {
      var elx = $(views[i]);
      if (elx && !elx.hidden) return views[i];
    }
    return 'channelView';
  }

  function refreshNavButtons() {
    var back = $('navBackBtn');
    var fwd = $('navForwardBtn');
    if (back) {
      var canBack = navIndex > 0;
      back.disabled = !canBack;
      back.style.opacity = canBack ? '' : '.45';
      back.style.cursor = canBack ? 'pointer' : 'default';
    }
    if (fwd) {
      var canFwd = navIndex >= 0 && navIndex < navHistory.length - 1;
      fwd.disabled = !canFwd;
      fwd.style.opacity = canFwd ? '' : '.45';
      fwd.style.cursor = canFwd ? 'pointer' : 'default';
    }
  }

  function navPush(entry) {
    if (navApplying) return;
    var cur = navHistory[navIndex];
    if (cur && cur.type === entry.type && cur.id === entry.id) return;
    navHistory = navHistory.slice(0, navIndex + 1);
    navHistory.push(entry);
    navIndex = navHistory.length - 1;
    if (navHistory.length > 100) {
      navHistory = navHistory.slice(navHistory.length - 100);
      navIndex = navHistory.length - 1;
    }
    refreshNavButtons();
  }

  function showOnlyView(viewId) {
    ['channelView', 'agentView', 'brainView', 'calView', 'settingsView', 'inboxView'].forEach(function (id) {
      var elx = $(id);
      if (elx) elx.hidden = id !== viewId;
    });
  }

  function applyNavEntry(entry) {
    navApplying = true;
    try {
      // Always leave overlays first so Back from a board/computer lands clean.
      var boardEditor = $('boardEditor');
      if (boardEditor) boardEditor.hidden = true;
      var computerPanel = $('computerPanel');
      if (computerPanel) computerPanel.hidden = true;
      var channelViewEl = $('channelView');
      if (channelViewEl) channelViewEl.classList.remove('split');
      var boardEditorEl = $('boardEditor');
      if (boardEditorEl) { boardEditorEl.hidden = true; boardEditorEl.classList.remove('board-expanded'); }

      if (entry.type === 'channel') {
        showOnlyView('channelView');
        if (entry.id && entry.id !== state.activeChannelId) {
          openChannel(entry.id);
        } else if (entry.name) {
          setChannelHeader(entry.name);
        }
      } else if (entry.type === 'view') {
        showOnlyView(entry.id);
        if (entry.id === 'brainView') loadBrain();
        if (entry.id === 'settingsView') loadSettingsIntegrations();
      }
    } finally {
      navApplying = false;
      refreshNavButtons();
    }
  }

  function navGo(delta) {
    var next = navIndex + delta;
    if (next < 0 || next >= navHistory.length) return;
    navIndex = next;
    applyNavEntry(navHistory[navIndex]);
    refreshNavButtons();
  }

  function wireNav() {
    var back = $('navBackBtn');
    var fwd = $('navForwardBtn');
    if (back) back.addEventListener('click', function () { navGo(-1); });
    if (fwd) fwd.addEventListener('click', function () { navGo(1); });

    // Sidebar toggle (panel button in the workspace head): collapse to the
    // slim icon rail and back. Remembered per browser.
    var panelBtn = document.querySelector('.panel-btn');
    var appEl = document.querySelector('.app');
    function applyCollapsed(collapsed) {
      if (appEl) appEl.classList.toggle('sidebar-collapsed', collapsed);
      if (panelBtn) {
        panelBtn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        panelBtn.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
      }
      try { localStorage.setItem('aa.sidebarCollapsed', collapsed ? '1' : ''); } catch (e) {}
    }
    var startCollapsed = false;
    try { startCollapsed = localStorage.getItem('aa.sidebarCollapsed') === '1'; } catch (e) {}
    applyCollapsed(startCollapsed);
    if (panelBtn) panelBtn.addEventListener('click', function () {
      applyCollapsed(!(appEl && appEl.classList.contains('sidebar-collapsed')));
    });

    // Collapsed-rail buttons reuse the full-sidebar actions.
    document.querySelectorAll('.rail-item').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var target = btn.getAttribute('data-rail');
        if (target === 'create') {
          var menuNow = $('createMenu');
          if (menuNow && !menuNow.hidden) closeCreateMenu();
          else openCreateMenuFrom(btn);
        } else if (target === 'agents') {
          var agentsBtn = $('agentsBtn');
          if (agentsBtn) agentsBtn.click();
        } else if (target === 'channels') {
          openBrowse();
          return;
          var addCh = document.querySelector('[data-section] [aria-label="Add channel"]');
          if (addCh) addCh.click();
        } else if (target === 'dms') {
          var dms = state.conversations.filter(function (c) { return c.kind === 'dm'; });
          if (dms.length) openConversation(dms[0].id, dms[0].name || 'Direct message');
          else {
            openDmPicker();
          }
        }
      });
    });
    document.addEventListener('keydown', function (e) {
      var tag = (document.activeElement && document.activeElement.tagName) || '';
      if (/INPUT|TEXTAREA|SELECT/.test(tag)) return;
      if (e.altKey && e.key === 'ArrowLeft') { e.preventDefault(); navGo(-1); }
      if (e.altKey && e.key === 'ArrowRight') { e.preventDefault(); navGo(1); }
    });

    // Boards tab: open the first board in the split panel (right side),
    // exactly like the reference — the boards list stays on the left.
    document.querySelectorAll('.tab[data-tab="Boards"]').forEach(function (tabBtn) {
      tabBtn.addEventListener('click', function () {
        setTimeout(function () {
          var editor = $('boardEditor');
          if (!editor || !editor.hidden) return;
          var first = document.querySelector('#boardsGrid .board-thumb');
          if (first) first.click();
        }, 0);
      }, true);
    });

    // Record channel opens (override the existing helper used by clicks).
    var originalOpenChannel = openChannel;
    openChannel = function (channelId) {
      var result = originalOpenChannel(channelId);
      var ch = state.channels.filter(function (c) { return c.id === channelId; })[0];
      navPush({ type: 'channel', id: channelId, name: ch ? ch.name : undefined });
      refreshNavButtons();
      return result;
    };

    // Record full-view opens (agent / brain / calendar buttons already exist).
    [['agentsBtn'], ['brainBtn'], ['calendarBtn']].forEach(function (pair) {
      var btn = $(pair[0]);
      if (!btn) return;
      btn.addEventListener('click', function () {
        setTimeout(function () {
          var view = currentTopView();
          if (view !== 'channelView') navPush({ type: 'view', id: view });
        }, 0);
      }, true);
    });

    // "Back to channel" affordances inside those views count as going back.
    ['brainBack', 'agentCancelBtn'].forEach(function (id) {
      var btn = $(id);
      if (!btn) return;
      btn.addEventListener('click', function () {
        setTimeout(function () { navGo(-1); }, 0);
      });
    });
    var calClose = $('calCloseBtn');
    if (calClose) calClose.addEventListener('click', function () { setTimeout(function () { navGo(-1); }, 0); });

    refreshNavButtons();
  }


  // ---------------- profile menu + settings (integrations) ----------------

  function signOut() {
    try { localStorage.removeItem('aa.authToken'); } catch (e) {}
    try { localStorage.removeItem('aa.workspaceId'); } catch (e) {}
    location.replace('login-page/index.html');
  }

  function openProfileMenu() {
    var menu = $('profileMenu');
    var foot = $('userFoot');
    if (!menu || !foot) return;
    // Fill from the real signed-in user.
    var me = state.me || {};
    var name = me.display_name || 'You';
    var av = $('profileMenuAvatar');
    if (av) av.textContent = initials(name);
    var nameEl = $('profileMenuName');
    if (nameEl) nameEl.textContent = name;
    var subEl = $('profileMenuSub');
    if (subEl) {
      var role = membershipRole() || 'Member';
      subEl.textContent = (state.workspace ? state.workspace.name : 'Workspace') + ' · ' + role;
    }
    var footAvatar = document.querySelector('.user-foot .user-avatar');
    if (footAvatar && av) av.style.background = footAvatar.style.background || '';

    var rect = foot.getBoundingClientRect();
    var width = 272;
    menu.hidden = false;
    var height = menu.offsetHeight || 230;
    var left = Math.min(rect.left, window.innerWidth - width - 12);
    var top = rect.top - height - 8;
    if (top < 8) top = rect.bottom + 8;
    menu.style.left = Math.max(8, left) + 'px';
    menu.style.top = top + 'px';
    foot.setAttribute('aria-expanded', 'true');
  }

  function closeProfileMenu() {
    var menu = $('profileMenu');
    var foot = $('userFoot');
    if (menu) menu.hidden = true;
    if (foot) foot.setAttribute('aria-expanded', 'false');
  }

  function membershipRole() {
    var me = state.me;
    if (!me || !state.members) return '';
    var mine = state.members.filter(function (m) { return m.user_id === me.user_id; })[0];
    return mine ? String(mine.role || '') : '';
  }

  function wireProfileMenu() {
    var foot = $('userFoot');
    var menu = $('profileMenu');
    if (foot && !foot.dataset.wired) {
      foot.dataset.wired = '1';
      foot.addEventListener('click', function (e) {
        e.stopPropagation();
        if (menu && menu.hidden) openProfileMenu(); else closeProfileMenu();
      });
      foot.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); foot.click(); }
      });
    }
    document.addEventListener('click', function (e) {
      if (menu && !menu.hidden && !menu.contains(e.target) && !(foot && foot.contains(e.target))) {
        closeProfileMenu();
      }
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closeProfileMenu();
      if ((e.ctrlKey || e.metaKey) && e.key === ',') { e.preventDefault(); openSettings(); }
    });
    var settingsBtn = $('profileSettingsBtn');
    if (settingsBtn) settingsBtn.addEventListener('click', function () { closeProfileMenu(); openSettings(); });
    var signOutBtn = $('profileSignOutBtn');
    if (signOutBtn) signOutBtn.addEventListener('click', signOut);
    var settingsSignOut = $('settingsSignOutBtn');
    if (settingsSignOut) settingsSignOut.addEventListener('click', signOut);
    var back = $('settingsBack');
    if (back) back.addEventListener('click', function () { navGo(-1); });
    // Integrations page controls: filters, search, account tab.
    var filters = $('settingsFilters');
    if (filters && !filters.dataset.wired) {
      filters.dataset.wired = '1';
      filters.addEventListener('click', function (e) {
        var b = e.target.closest('.settings-filter');
        if (!b) return;
        filters.querySelectorAll('.settings-filter').forEach(function (x) { x.classList.remove('active'); });
        b.classList.add('active');
        settingsState.filter = b.getAttribute('data-filter') || 'all';
        renderSettingsIntegrations();
      });
    }
    var search = $('settingsSearch');
    if (search && !search.dataset.wired) {
      search.dataset.wired = '1';
      search.addEventListener('input', function () {
        settingsState.query = search.value.trim();
        renderSettingsIntegrations();
      });
    }
    var tabs = document.querySelectorAll('.settings-tab');
    tabs.forEach(function (tab) {
      tab.addEventListener('click', function () {
        tabs.forEach(function (t) { t.classList.remove('active'); });
        tab.classList.add('active');
        var name = tab.getAttribute('data-tab');
        var integ = $('settingsIntegrations');
        var acct = $('settingsAccount');
        var audit = $('settingsAudit');
        if (integ) integ.hidden = name !== 'integrations';
        if (acct) acct.hidden = name !== 'account';
        if (audit) audit.hidden = name !== 'audit';
        if (name === 'audit') showAudit();
      });
    });
  }

  function openSettings() {
    navPush({ type: 'view', id: 'settingsView' });
    applyNavEntry({ type: 'view', id: 'settingsView' });
  }

  // ---------------- audit log (Settings → Audit log) ----------------
  // Reads the real WorkspaceActivity records every service writes: who did
  // what, to which target, when. Names resolve from the loaded members and
  // agents; nothing is invented for unknown actors.
  var AUDIT_PAGE = 50;
  var auditState = { entries: [], filter: 'all', offset: 0, hasMore: false, loaded: false };

  var AUDIT_ACTION_LABELS = {
    'workspace.created': 'Created the workspace',
    'workspace.updated': 'Updated workspace settings',
    'workspace.deleted': 'Deleted the workspace',
    'member.added': 'Added a member',
    'member.role_changed': 'Changed a member role',
    'member.removed': 'Removed a member',
    'member.invited': 'Invited someone',
    'member.invite_link_created': 'Created an invite link',
    'member.invitation_revoked': 'Revoked an invitation',
    'member.invitation_accepted': 'Accepted an invitation',
    'agent.created': 'Created an agent',
    'agent.updated': 'Updated an agent',
    'agent.deleted': 'Deleted an agent',
    'agent.linked': 'Linked an agent to a channel',
    'agent.invoked': 'Ran an agent',
    'agent.tool': 'An agent used a tool',
    'agent_computer.started': 'Started an agent computer',
    'agent_computer.stopped': 'Stopped an agent computer',
    'delegation.started': 'Delegated work to an agent',
    'swarm.created': 'Started a team run',
    'channel.created': 'Created a channel',
    'channel.updated': 'Updated a channel',
    'channel.archived': 'Archived a channel',
    'channel.joined': 'Joined a channel',
    'channel.left': 'Left a channel',
    'conversation.members_added': 'Added people to a chat',
    'conversation.member_removed': 'Removed someone from a chat',
    'dm.created': 'Started a direct message',
    'group_dm.created': 'Started a group message',
    'message.created': 'Posted a message',
    'project.created': 'Created a project',
    'project.updated': 'Updated a project',
    'project.deleted': 'Deleted a project',
    'task.created': 'Created a task',
    'task.deleted': 'Deleted a task',
    'label.created': 'Created a label',
    'label.updated': 'Updated a label',
    'label.deleted': 'Deleted a label',
    'document.uploaded': 'Uploaded a document',
    'document.deleted': 'Deleted a document',
    'automation.created': 'Created an automation',
    'automation.deleted': 'Deleted an automation',
  };

  function auditLabel(action) {
    if (AUDIT_ACTION_LABELS[action]) return AUDIT_ACTION_LABELS[action];
    // Unknown action: show it readably rather than guessing a meaning.
    var parts = String(action || '').split('.');
    var verb = (parts.length > 1 ? parts.slice(1).join(' ') : parts[0] || 'activity').replace(/_/g, ' ');
    return verb.charAt(0).toUpperCase() + verb.slice(1);
  }

  function auditActor(entry) {
    var id = entry.actor_id;
    if (state.agentBySystemUser[id]) return state.agentBySystemUser[id].name;
    return state.membersById[id] || 'Someone';
  }

  function auditCategory(action) {
    var prefix = String(action || '').split('.')[0];
    if (prefix.indexOf('agent') === 0 || prefix === 'swarm' || prefix === 'delegation') return 'agents';
    if (prefix === 'member') return 'members';
    if (prefix === 'channel' || prefix === 'conversation' || prefix === 'dm' || prefix === 'group_dm' || prefix === 'message') return 'channels';
    if (prefix === 'workspace') return 'workspace';
    return 'other';
  }

  function auditWhen(iso) {
    if (!iso) return '—';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    var now = Date.now();
    var diff = Math.max(0, now - d.getTime()) / 1000;
    if (diff < 60) return 'just now';
    if (diff < 3600) return Math.floor(diff / 60) + ' min ago';
    if (diff < 86400) return Math.floor(diff / 3600) + ' h ago';
    if (diff < 7 * 86400) return Math.floor(diff / 86400) + ' d ago';
    return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  }

  function auditTarget(entry) {
    if (!entry.target_type) return '';
    var short = String(entry.target_id || '').slice(0, 8);
    return entry.target_type + (short ? ' · ' + short : '');
  }

  function renderAudit() {
    var list = $('auditList');
    if (!list) return;
    list.innerHTML = '';
    var entries = auditState.entries.filter(function (e) {
      return auditState.filter === 'all' || auditCategory(e.action) === auditState.filter;
    });
    if (!entries.length) {
      var empty = !auditState.loaded
        ? 'Loading activity…'
        : (auditState.filter === 'all'
            ? 'No activity recorded yet.'
            : 'No ' + auditState.filter + ' activity in the loaded window.');
      list.appendChild(el('div', 'settings-loading', empty));
    }
    entries.forEach(function (entry) {
      var row = document.createElement('div');
      row.className = 'audit-row';
      row.dataset.auditId = entry.id;
      var who = el('span', 'audit-who', auditActor(entry));
      var what = el('span', 'audit-what', auditLabel(entry.action));
      var target = el('span', 'audit-target', auditTarget(entry));
      var when = el('span', 'audit-when', auditWhen(entry.created_at));
      when.title = entry.created_at ? new Date(entry.created_at).toLocaleString() : '';
      row.appendChild(who); row.appendChild(what); row.appendChild(target); row.appendChild(when);
      list.appendChild(row);
    });
    var more = $('auditMoreBtn');
    if (more) more.hidden = !auditState.hasMore;
  }

  function loadAudit(reset) {
    if (!state.workspace) return Promise.resolve();
    if (reset) {
      auditState.entries = [];
      auditState.offset = 0;
      auditState.loaded = false;
    }
    var list = $('auditList');
    if (list && !auditState.loaded) list.innerHTML = '<div class="settings-loading">Loading activity…</div>';
    return API.listActivity(state.workspace.id, AUDIT_PAGE + auditState.offset).then(function (all) {
      all = all || [];
      // The endpoint returns everything up to limit; keep only the page at
      // offset and append it, so "Load more" grows the list instead of
      // replacing it.
      var page = all.slice(auditState.offset, auditState.offset + AUDIT_PAGE);
      auditState.entries = auditState.entries.concat(page);
      auditState.hasMore = page.length === AUDIT_PAGE;
      auditState.loaded = true;
      renderAudit();
    }).catch(function (err) {
      auditState.loaded = true;
      if (list) list.innerHTML = '';
      list.appendChild(el('div', 'settings-loading', 'Could not load activity: ' + err.message));
    });
  }

  function wireAudit() {
    var filters = $('auditFilters');
    if (filters && !filters.dataset.wired) {
      filters.dataset.wired = '1';
      filters.addEventListener('click', function (e) {
        var b = e.target.closest('.settings-filter');
        if (!b) return;
        filters.querySelectorAll('.settings-filter').forEach(function (x) { x.classList.remove('active'); });
        b.classList.add('active');
        auditState.filter = b.getAttribute('data-filter') || 'all';
        renderAudit();
      });
    }
    var refresh = $('auditRefreshBtn');
    if (refresh) refresh.addEventListener('click', function () { loadAudit(true); });
    var more = $('auditMoreBtn');
    if (more) more.addEventListener('click', function () { auditState.offset += AUDIT_PAGE; loadAudit(false); });
  }

  function showAudit() {
    wireAudit();
    if (!auditState.loaded) loadAudit(true);
    else renderAudit();
  }

  // Integration rows: the catalogue comes from the backend registry, the
  // status from what is really connected in this workspace.
  var settingsState = { providers: [], connected: {}, filter: 'all', query: '', loaded: false };

  function loadSettingsIntegrations() {
    if (!state.workspace) return Promise.resolve();
    var list = $('settingsIntegrationsList');
    if (list && !settingsState.loaded) list.innerHTML = '<div class="settings-loading">Loading apps…</div>';
    return Promise.all([
      API.integrationProviders().catch(function () { return []; }),
      API.listIntegrations(state.workspace.id).catch(function () { return []; }),
    ]).then(function (res) {
      settingsState.providers = res[0] || [];
      settingsState.connected = {};
      (res[1] || []).forEach(function (it) {
        if (it && it.provider && String(it.status) === 'connected') settingsState.connected[it.provider] = it;
      });
      settingsState.loaded = true;
      renderSettingsIntegrations();
      fillSettingsAccount();
    });
  }

  function fillSettingsAccount() {
    var me = state.me || {};
    var nameEl = $('settingsAccountName');
    if (nameEl) nameEl.textContent = me.display_name || 'You';
    var wsEl = $('settingsAccountWorkspace');
    if (wsEl) wsEl.textContent = state.workspace ? state.workspace.name : '—';
    var roleEl = $('settingsAccountRole');
    if (roleEl) roleEl.textContent = membershipRole() || 'Member';
  }

  function renderSettingsIntegrations() {
    var list = $('settingsIntegrationsList');
    if (!list) return;
    list.innerHTML = '';
    var providers = settingsState.providers.slice();
    if (!providers.length) {
      list.appendChild(el('div', 'settings-loading', 'Could not load the app catalogue from the backend.'));
      return;
    }
    var q = settingsState.query.toLowerCase();
    providers = providers.filter(function (p) {
      var connected = !!settingsState.connected[p.slug];
      if (settingsState.filter === 'connected' && !connected) return false;
      if (settingsState.filter === 'not' && connected) return false;
      if (q && (p.name + ' ' + (p.category || '') + ' ' + (p.description || '')).toLowerCase().indexOf(q) === -1) return false;
      return true;
    });
    if (!providers.length) {
      list.appendChild(el('div', 'settings-loading', 'No apps match this filter.'));
      return;
    }
    var groups = {};
    providers.forEach(function (p) {
      var g = p.category || 'Other';
      (groups[g] = groups[g] || []).push(p);
    });
    var CATEGORY_LABELS = {
      email: 'Email and calendar', chat: 'Chat', crm: 'CRM and sales', support: 'Support and on-call',
      project: 'Projects and tasks', files: 'Docs, sheets and files', billing: 'Billing',
      code: 'Code and data', design: 'Design and marketing', calendar: 'Email and calendar',
      meetings: 'Meetings and calls', data: 'Code and data', marketing: 'Design and marketing',
    };
    Object.keys(groups).sort().forEach(function (g) {
      var label = CATEGORY_LABELS[g] || (g.charAt(0).toUpperCase() + g.slice(1));
      list.appendChild(el('div', 'settings-group-label', label));
      groups[g].forEach(function (p) { list.appendChild(integrationRow(p)); });
    });
  }

  function integrationRow(provider) {
    var connected = settingsState.connected[provider.slug];
    var row = el('div', 'settings-row');
    var app = el('div', 'settings-app');
    var icon = el('span', 'settings-app-icon', (provider.name || '?').trim().charAt(0).toUpperCase());
    icon.style.background = '#5b6a84';
    app.appendChild(icon);
    app.appendChild(el('span', 'settings-app-name', provider.name || provider.slug));
    row.appendChild(app);
    row.appendChild(el('div', 'settings-cap', provider.description || ''));
    row.appendChild(el('div', 'settings-status' + (connected ? ' connected' : ''), connected ? 'Connected' : 'Not connected'));
    var btn = el('button', 'settings-connect-btn' + (connected ? ' disconnect' : ''), connected ? 'Disconnect' : 'Connect');
    btn.type = 'button';
    btn.addEventListener('click', function () { toggleIntegration(provider, connected, btn); });
    row.appendChild(btn);
    return row;
  }

  function toggleIntegration(provider, connected, btn) {
    if (!state.workspace) return;
    if (connected) {
      btn.disabled = true;
      API.deleteIntegration(state.workspace.id, connected.id).then(function () {
        toast(provider.name + ' disconnected');
        settingsState.loaded = false;
        loadSettingsIntegrations();
      }).catch(function (e) { btn.disabled = false; toast(e.message); });
      return;
    }
    btn.disabled = true;
    btn.textContent = '…';
    API.startOAuth(state.workspace.id, provider.slug, location.href).then(function (r) {
      // Real OAuth: the provider's own consent page decides what is granted.
      if (r && r.authorize_url) location.href = r.authorize_url;
      else { btn.disabled = false; btn.textContent = 'Connect'; toast('The backend did not return an authorize URL'); }
    }).catch(function (e) {
      btn.disabled = false;
      btn.textContent = 'Connect';
      toast('Could not start connecting: ' + e.message);
    });
  }

  // ---------------- notifications ----------------
  // The bell lists what actually happened in the workspace: agent runs that
  // are running or just finished/failed, and approvals waiting for a Manager.
  // Nothing is invented - every row is a real run or approval from the API.
  var notifState = { runs: [], approvals: [], loaded: false, open: false };

  var NOTIF_SEEN_KEY = 'aa.notifSeenAt';
  function notifSeenAt() {
    try { return localStorage.getItem(NOTIF_SEEN_KEY) || ''; } catch (e) { return ''; }
  }

  // A row is unread when it happened after the last "mark all read".
  function notifIsUnread(at) {
    var seen = notifSeenAt();
    return !!at && (!seen || String(at) > seen);
  }

  // A deadline reads as "in 20 min" / "2 h ago", not as a past "ago".
  function notifWhen(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '—';
    var diff = d.getTime() - Date.now();
    var abs = Math.abs(diff) / 1000;
    var text = abs < 60 ? 'just now'
      : abs < 3600 ? Math.max(1, Math.round(abs / 60)) + ' min'
      : abs < 86400 ? Math.round(abs / 3600) + ' h'
      : Math.round(abs / 86400) + ' d';
    if (text === 'just now') return text;
    return diff >= 0 ? 'in ' + text : text + ' ago';
  }

  function notifAgentName(id) {    var a = agentById(id);
    return a ? a.name : 'An agent';
  }

  function notifRunRow(run) {
    var status = String(run.status || '').toLowerCase();
    var running = status === 'running' || status === 'queued' || status === 'pending';
    var failed = status === 'failed' || status === 'cancelled';
    var prompt = cleanTaskText(swarmGoalText(run.prompt || '')).slice(0, 140);
    var line = running
      ? notifAgentName(run.agent_id) + ' is working on ' + (prompt ? '“' + prompt + '”' : 'a task')
      : failed
        ? notifAgentName(run.agent_id) + (status === 'cancelled' ? ' stopped' : ' failed') + ' on ' + (prompt ? '“' + prompt + '”' : 'a task')
        : notifAgentName(run.agent_id) + ' finished ' + (prompt ? '“' + prompt + '”' : 'a task');
    return {
      kind: running ? 'running' : failed ? 'failed' : 'done',
      at: run.finished_at || run.started_at || run.created_at || '',
      title: line,
      meta: (run.model ? run.model + ' · ' : '') + auditWhen(run.finished_at || run.started_at || run.created_at),
      unread: notifIsUnread(run.finished_at || run.started_at || run.created_at),
      error: failed && run.error ? String(run.error).slice(0, 160) : '',
      onClick: function () {
        closeNotifPanel();
        if (run.conversation_id) openChannel(run.conversation_id);
      },
    };
  }

  function notifApprovalRow(a) {
    return {
      kind: 'approval',
      at: a.created_at || '',
      title: 'Approval needed: ' + (a.summary || 'A risky step is waiting for your decision.'),
      meta: 'Waiting since ' + auditWhen(a.created_at) + (a.expires_at ? ' · expires ' + notifWhen(a.expires_at) : ''),
      unread: notifIsUnread(a.created_at),
      approvalId: a.id,
      executionId: a.execution_id,
    };
  }

  function loadNotifications() {
    if (!state.workspace) return Promise.resolve();
    var ws = state.workspace.id;
    return Promise.all([
      API.listAgentRuns(ws, { limit: 15 }).then(function (res) { return (res && res.items) || res || []; }).catch(function () { return []; }),
      API.listApprovals(ws, { status: 'pending', limit: 20 }).catch(function () { return []; }),
    ]).then(function (res) {
      notifState.runs = res[0] || [];
      notifState.approvals = res[1] || [];
      notifState.loaded = true;
      renderNotifications();
    });
  }

  function notifCount() {
    var approvals = notifState.approvals.length;
    var runs = notifState.runs.filter(function (r) {
      var s = String(r.status || '').toLowerCase();
      var at = r.finished_at || r.started_at || r.created_at;
      return (s === 'running' || s === 'failed') && notifIsUnread(at);
    }).length;
    return approvals + runs;
  }

  function renderNotifications() {
    var badge = $('notifBadge');
    var n = notifCount();
    if (badge) {
      badge.textContent = n > 9 ? '9+' : String(n);
      badge.hidden = n === 0;
    }
    var list = $('notifList');
    if (!list) return;
    list.innerHTML = '';
    if (!notifState.loaded) {
      list.appendChild(el('div', 'notif-empty', 'Loading…'));
      return;
    }
    if (notifState.approvals.length) {
      list.appendChild(el('div', 'notif-group-label', 'Waiting for your approval'));
      notifState.approvals.forEach(function (a) { list.appendChild(notifItem(notifApprovalRow(a))); });
    }
    // Newest real activity first; running rows keep their place by start time.
    var runs = notifState.runs.slice().sort(function (a, b) {
      var ta = a.finished_at || a.started_at || a.created_at || '';
      var tb = b.finished_at || b.started_at || b.created_at || '';
      return String(tb) < String(ta) ? -1 : 1;
    });
    if (runs.length) {
      list.appendChild(el('div', 'notif-group-label', 'Agent activity'));
      runs.forEach(function (r) { list.appendChild(notifItem(notifRunRow(r))); });
    }
    if (!notifState.approvals.length && !runs.length) {
      list.appendChild(el('div', 'notif-empty', 'No notifications yet. Agent runs and approvals will show up here.'));
    }
  }

  function notifItem(row) {
    var item = el('div', 'notif-item ' + row.kind + (row.unread ? '' : ' read'));
    item.appendChild(el('span', 'notif-dot'));
    var body = el('div', 'notif-body');
    var line = el('div', 'notif-line');
    line.textContent = row.title;
    body.appendChild(line);
    if (row.meta) body.appendChild(el('div', 'notif-meta', row.meta));
    if (row.error) body.appendChild(el('div', 'notif-meta', row.error));
    if (row.approvalId) {
      // A Manager decides here; the backend re-checks the role, so a
      // Member's click is refused with a clear toast instead of hidden UI.
      var actions = el('div', 'notif-actions');
      var approve = el('button', 'notif-decide approve', 'Approve');
      var deny = el('button', 'notif-decide', 'Deny');
      approve.type = 'button';
      deny.type = 'button';
      [approve, deny].forEach(function (b) { b.disabled = true; });
      if (membershipRole() === 'manager' || membershipRole() === 'owner') {
        approve.disabled = false;
        deny.disabled = false;
      }
      function decide(ok, btn) {
        approve.disabled = true;
        deny.disabled = true;
        btn.textContent = '…';
        API.decideApproval(state.workspace.id, row.executionId, ok).then(function () {
          toast(ok ? 'Approved' : 'Denied');
          loadNotifications();
        }).catch(function (e) {
          toast(e.message || 'Could not decide');
          approve.disabled = false;
          deny.disabled = false;
          approve.textContent = 'Approve';
          deny.textContent = 'Deny';
        });
      }
      approve.addEventListener('click', function () { decide(true, approve); });
      deny.addEventListener('click', function () { decide(false, deny); });
      actions.appendChild(approve);
      actions.appendChild(deny);
      body.appendChild(actions);
    } else if (row.onClick) {
      var cta = el('div', 'notif-cta', 'Open channel →');
      body.appendChild(cta);
      item.style.cursor = 'pointer';
      item.addEventListener('click', row.onClick);
    }
    item.appendChild(body);
    return item;
  }

  function positionNotifPanel() {
    var panel = $('notifPanel');
    var btn = $('notifBtn');
    if (!panel || !btn) return;
    var r = btn.getBoundingClientRect();
    var w = Math.min(348, window.innerWidth - 24);
    panel.style.width = w + 'px';
    panel.style.left = Math.max(12, Math.min(r.right - w, window.innerWidth - w - 12)) + 'px';
    panel.style.top = (r.bottom + 8) + 'px';
  }

  function openNotifPanel() {
    var panel = $('notifPanel');
    if (!panel) return;
    positionNotifPanel();
    panel.hidden = false;
    notifState.open = true;
    $('notifBtn').setAttribute('aria-expanded', 'true');
    loadNotifications();
  }

  function closeNotifPanel() {
    var panel = $('notifPanel');
    if (panel) panel.hidden = true;
    notifState.open = false;
    var btn = $('notifBtn');
    if (btn) btn.setAttribute('aria-expanded', 'false');
  }

  function markAllRead() {
    try { localStorage.setItem(NOTIF_SEEN_KEY, new Date().toISOString()); } catch (e) {}
    renderNotifications();
  }

  function wireNotifications() {
    var btn = $('notifBtn');
    var panel = $('notifPanel');
    if (!btn || !panel) return;
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (panel.hidden) openNotifPanel(); else closeNotifPanel();
    });
    panel.addEventListener('click', function (e) { e.stopPropagation(); });
    document.addEventListener('click', function () { if (!panel.hidden) closeNotifPanel(); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !panel.hidden) closeNotifPanel(); });
    window.addEventListener('resize', function () { if (!panel.hidden) positionNotifPanel(); });
    var mark = $('notifMarkRead');
    if (mark) mark.addEventListener('click', markAllRead);
    // The badge is a real count, so refresh it after the workspace loads and
    // whenever a run event arrives.
    if (state.workspace) loadNotifications();
  }


  function openCreateMenuFrom(anchorEl) {
    var menu = $('createMenu');
    if (!menu || !anchorEl) return;
    var r = anchorEl.getBoundingClientRect();
    var menuW = Math.min(288, window.innerWidth - 32);
    var left, top;
    if (document.querySelector('.app').classList.contains('sidebar-collapsed')) {
      left = Math.min(r.right + 12, window.innerWidth - menuW - 12);
      top = Math.max(12, Math.min(r.top, window.innerHeight - 270));
    } else {
      left = Math.max(12, Math.min(r.left, window.innerWidth - menuW - 12));
      top = r.bottom + 8;
    }
    menu.style.width = menuW + 'px';
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
    menu.hidden = false;
  }
  function closeCreateMenu() { var m = $('createMenu'); if (m) m.hidden = true; }
  function closeDialog(id) { var x = $(id); if (x) x.hidden = true; }
  function openChannelModalLive() {
    var backdrop = $('channelModalBackdrop');
    if (backdrop) backdrop.hidden = false;
    var nameEl = $('channelName');
    if (nameEl) nameEl.focus();
  }

  // ---- Browse channels ----
  var browseFilter = 'all';
  function isJoinedChannel(ch) {
    return !!(state.me && (ch.member_ids || []).map(String).indexOf(String(state.me.user_id)) !== -1);
  }
  function renderBrowse() {
    var list = $('browseList');
    if (!list) return;
    list.innerHTML = '';
    var q = ($('browseSearch') ? $('browseSearch').value.trim().toLowerCase() : '');
    var shown = 0;
    state.channels.forEach(function (ch) {
      if (q && (ch.name || '').toLowerCase().indexOf(q) === -1 && (ch.description || '').toLowerCase().indexOf(q) === -1) return;
      var joined = isJoinedChannel(ch);
      var archived = !!ch.archived_at;
      if (browseFilter === 'joined' && !joined) return;
      if (browseFilter === 'canjoin' && (joined || archived || ch.visibility === 'private')) return;
      if (browseFilter === 'archived' && !archived) return;
      if (browseFilter === 'all' && archived) return;
      shown++;
      var row = document.createElement('div');
      row.className = 'browse-row';
      row.setAttribute('role', 'button');
      row.tabIndex = 0;
      var hash = document.createElement('span');
      hash.className = 'browse-hash';
      hash.textContent = '#';
      var info = document.createElement('div');
      info.className = 'browse-info';
      var nm = document.createElement('div');
      nm.className = 'browse-name';
      nm.textContent = ch.name || 'Unnamed channel';
      var desc = document.createElement('div');
      desc.className = 'browse-desc';
      desc.textContent = ch.description || 'Everyone in the workspace.';
      var meta = document.createElement('div');
      meta.className = 'browse-meta';
      var mc = (ch.member_ids || []).length;
      meta.textContent = mc + (mc === 1 ? ' member' : ' members') + ' · ' +
        (ch.visibility === 'private' ? 'Private' : 'Public') + (archived ? ' · Archived' : '');
      info.appendChild(nm); info.appendChild(desc); info.appendChild(meta);
      row.appendChild(hash); row.appendChild(info);
      if (joined) {
        var j = document.createElement('span');
        j.className = 'browse-joined';
        var av = document.createElement('span');
        av.className = 'browse-av';
        av.textContent = state.me ? initials(state.me.display_name) : 'J';
        j.appendChild(av);
        j.appendChild(document.createTextNode('Joined'));
        row.appendChild(j);
        row.addEventListener('click', function () { closeDialog('browseBackdrop'); openChannel(ch.id); });
      } else if (!archived) {
        var joinBtn = document.createElement('button');
        joinBtn.type = 'button';
        joinBtn.className = 'browse-join-btn';
        joinBtn.textContent = 'Join';
        joinBtn.addEventListener('click', function (e) {
          e.stopPropagation();
          API.joinChannel(state.workspace.id, ch.id).then(function () {
            toast('Joined #' + (ch.name || 'channel'));
            return loadChannels();
          }).then(function () { renderBrowse(); openChannel(ch.id); })
           .catch(function (err) { toast(err.message); });
        });
        row.appendChild(joinBtn);
      }
      list.appendChild(row);
    });
    var empty = $('browseEmpty');
    if (empty) empty.hidden = shown > 0;
  }
  function openBrowse() {
    if (!state.online) { toast('Backend offline — connect to browse channels'); return; }
    loadChannels().then(function () {
      renderBrowse();
      var b = $('browseBackdrop'); if (b) b.hidden = false;
      var search = $('browseSearch'); if (search) search.focus();
    });
  }

  // ---- DM picker ----
  function renderDmPeople() {
    var list = $('dmPeopleList');
    if (!list) return;
    list.innerHTML = '';
    var q = ($('dmSearch') ? $('dmSearch').value.trim().toLowerCase() : '');
    var shown = 0;
    function addRow(opts) {
      // opts: {name, roleLabel, available, onPick, color}
      if (q && opts.name.toLowerCase().indexOf(q) === -1) return;
      shown++;
      var row = document.createElement('button');
      row.type = 'button';
      row.className = 'people-row';
      if (!opts.available) { row.disabled = true; row.title = opts.roleLabel; }
      var av = document.createElement('span');
      av.className = 'people-av';
      av.textContent = initials(opts.name);
      if (opts.color) av.style.background = opts.color + '33';
      var info = document.createElement('span');
      info.className = 'people-info';
      var nm = document.createElement('div');
      nm.className = 'people-name';
      nm.textContent = opts.name;
      var rl = document.createElement('div');
      rl.className = 'people-role';
      rl.textContent = opts.roleLabel;
      info.appendChild(nm); info.appendChild(rl);
      row.appendChild(av); row.appendChild(info);
      if (opts.available) row.addEventListener('click', opts.onPick);
      list.appendChild(row);
    }
    (state.members || []).forEach(function (m) {
      if (state.me && m.user_id === state.me.user_id) return;
      addRow({
        name: state.membersById[m.user_id] || 'Member',
        roleLabel: m.role === 'manager' ? 'Manager' : 'Member',
        available: true,
        onPick: function () {
          API.createDM(state.workspace.id, m.user_id).then(function (conv) {
            closeDialog('dmBackdrop');
            return loadConversations().then(function () {
              openConversation(conv.id, state.membersById[m.user_id] || 'Member');
              toast('Direct message with ' + (state.membersById[m.user_id] || 'Member'));
            });
          }).catch(function (err) { toast(err.message); });
        }
      });
    });
    // Agents can be messaged personally too: their system user is not a
    // workspace member, but the backend accepts a DM with a workspace agent.
    var memberIds = {};
    (state.members || []).forEach(function (m) { memberIds[String(m.user_id)] = true; });
    (state.agents || []).forEach(function (a) {
      if (!a.system_user_id) return;
      addRow({
        name: a.name,
        roleLabel: memberIds[String(a.system_user_id)] ? 'Agent · workspace member' : 'Agent',
        available: true,
        color: a.profile_color,
        onPick: function () {
          API.createDM(state.workspace.id, a.system_user_id).then(function (conv) {
            closeDialog('dmBackdrop');
            return loadConversations().then(function () {
              openConversation(conv.id, a.name);
              toast('Direct message with ' + a.name);
            });
          }).catch(function (err) { toast(err.message); });
        }
      });
    });
    var empty = $('dmEmpty');
    if (empty) empty.hidden = shown > 0;
  }
  function openDmPicker() {
    if (!state.online) { toast('Backend offline'); return; }
    renderDmPeople();
    var b = $('dmBackdrop'); if (b) b.hidden = false;
    var search = $('dmSearch'); if (search) search.focus();
  }

  // ---- Routine creator ----
  function fillRoutineChannels() {
    var sel = $('routineChannel');
    if (!sel) return;
    sel.innerHTML = '';
    state.channels.forEach(function (ch) {
      var opt = document.createElement('option');
      opt.value = ch.id;
      opt.textContent = '#' + (ch.name || 'channel');
      sel.appendChild(opt);
    });
    if (state.activeChannelId) sel.value = state.activeChannelId;
    if (!state.channels.length) {
      var opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No channels yet — create one first';
      sel.appendChild(opt);
    }
  }
  function openRoutine() {
    if (!state.online) { toast('Backend offline'); return; }
    fillRoutineChannels();
    var b = $('routineBackdrop'); if (b) b.hidden = false;
    var n = $('routineName'); if (n) n.focus();
  }
  function submitRoutine(e) {
    e.preventDefault();
    var nameEl = $('routineName'), channelEl = $('routineChannel'), everyEl = $('routineEvery'),
      msgEl = $('routineMessage'), taskEl = $('routineTask'), approvalEl = $('routineApproval');
    var name = nameEl ? nameEl.value.trim() : '';
    var channelId = channelEl ? channelEl.value : '';
    var message = msgEl ? msgEl.value.trim() : '';
    if (!name) { toast('Give the routine a name'); if (nameEl) nameEl.focus(); return; }
    if (!channelId) { toast('Create a channel first, then add the routine'); return; }
    if (!message) { toast('Write the message this routine should post'); if (msgEl) msgEl.focus(); return; }
    var actions = [{ type: 'post_message', conversation_id: channelId, body: message }];
    var taskTitle = taskEl ? taskEl.value.trim() : '';
    if (taskTitle) actions.push({ type: 'create_task', title: taskTitle });
    API.createAutomation(state.workspace.id, {
      name: name,
      description: 'Scheduled routine created from the page',
      trigger: 'schedule',
      condition: {},
      actions: actions,
      is_enabled: true,
      requires_approval: !!(approvalEl && approvalEl.checked),
      schedule_config: { interval_seconds: Number(everyEl ? everyEl.value : 3600) }
    }).then(function (rule) {
      closeDialog('routineBackdrop');
      toast('Routine "' + rule.name + '" created — running once now, then on its schedule');
      return API.triggerAutomation(state.workspace.id, rule.id, {});
    }).then(function () {
      if (state.activeChannelId) loadMessages(state.activeChannelId);
      loadTasks();
    }).catch(function (err) { toast('Could not create routine: ' + err.message); });
  }

  // ---- People dialog ----
  var peopleInChannel = {};
  function loadChannelMemberIds() {
    if (!state.activeChannelId || !state.online) return Promise.resolve();
    return API.listConversationMembers(state.workspace.id, state.activeChannelId)
      .then(function (rows) {
        peopleInChannel = {};
        (rows || []).forEach(function (r) { peopleInChannel[r.user_id] = true; });
      })
      .catch(function () {
        var ch = state.channels.filter(function (c) { return c.id === state.activeChannelId; })[0];
        peopleInChannel = {};
        if (ch) (ch.member_ids || []).forEach(function (id) { peopleInChannel[id] = true; });
      });
  }
  function peopleRoleLabel(m) {
    if (state.workspace && m.user_id === state.workspace.owner_id) return 'Owner';
    return m.role === 'manager' ? 'Manager' : 'Member';
  }
  function renderPeople() {
    var list = $('peopleList');
    if (!list) return;
    list.innerHTML = '';
    var q = ($('peopleSearch') ? $('peopleSearch').value.trim().toLowerCase() : '');
    var shown = 0;
    (state.members || []).forEach(function (m) {
      var isYou = !!(state.me && m.user_id === state.me.user_id);
      var name = state.membersById[m.user_id] || 'Member';
      if (q && name.toLowerCase().indexOf(q) === -1 && (m.email || '').toLowerCase().indexOf(q) === -1) return;
      shown++;
      var inChannel = !!peopleInChannel[m.user_id];
      var row = document.createElement('div');
      row.className = 'people-row' + (inChannel ? ' is-in' : '');
      var av = document.createElement('span');
      av.className = 'people-av';
      av.textContent = initials(name);
      if (isYou) {
        var dot = document.createElement('span');
        dot.className = 'on-dot';
        av.appendChild(dot);
      }
      var info = document.createElement('span');
      info.className = 'people-info';
      var nm = document.createElement('div');
      nm.className = 'people-name';
      nm.textContent = name + (isYou ? ' (You)' : '');
      var rl = document.createElement('div');
      rl.className = 'people-role';
      rl.textContent = peopleRoleLabel(m);
      info.appendChild(nm); info.appendChild(rl);
      row.appendChild(av); row.appendChild(info);
      if (!isYou) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'people-add';
        btn.textContent = inChannel ? 'In channel ✓' : 'Add';
        btn.addEventListener('click', function () {
          if (inChannel) return;
          if (!state.activeChannelId) { toast('Open a channel first'); return; }
          API.addConversationMembers(state.workspace.id, state.activeChannelId, [m.user_id])
            .then(function () {
              peopleInChannel[m.user_id] = true;
              toast(name + ' added to #' + (currentChannelName() || 'channel'));
              renderPeople();
              loadChannels();
              refreshMembersModalLive();
            }).catch(function (err) { toast(err.message); });
        });
        row.appendChild(btn);
      }
      list.appendChild(row);
    });
    if (!shown) list.appendChild(el('p', 'browse-empty', 'No people match your search.'));
  }
  function openPeople() {
    if (!state.online) { toast('Backend offline'); return; }
    var sub = $('peopleSubtitle');
    if (sub) sub.textContent = '#' + (currentChannelName() || 'channel') + ' · new';
    var box = $('peopleInviteBox'); if (box) box.hidden = true;
    var res = $('peopleInviteResult'); if (res) res.textContent = '';
    loadChannelMemberIds().then(function () {
      renderPeople();
      var b = $('peopleBackdrop'); if (b) b.hidden = false;
      var search = $('peopleSearch'); if (search) search.focus();
    });
  }

  // ---- Channel members modal (live) ----
  var membersLinkedAgents = {};
  function openMembersModalLive(tab) {
    if (!state.online) { toast('Backend offline'); return; }
    if (!state.activeChannelId) { toast('Open a channel first'); return; }
    var backdrop = $('membersBackdrop');
    if (backdrop) backdrop.hidden = false;
    var tabBtn = (tab === 'Agents' ? $('membersAgentsTab') : $('membersPeopleTab'));
    if (tabBtn) tabBtn.click();
    setTimeout(refreshMembersModalLive, 0);
  }
  function refreshMembersModalLive() {
    if (!state.activeChannelId || !state.online) return;
    var query = ($('membersSearch') ? $('membersSearch').value.trim().toLowerCase() : '');
    loadChannelMemberIds().then(function () {
      var peopleList = $('membersPeopleList');
      if (peopleList) {
        peopleList.innerHTML = '';
        var shownPeople = 0;
        (state.members || []).forEach(function (m) {
          if (!peopleInChannel[m.user_id]) return;
          var name = state.membersById[m.user_id] || 'Member';
          if (query && name.toLowerCase().indexOf(query) === -1) return;
          shownPeople++;
          var row = document.createElement('div');
          row.className = 'members-person-row';
          var av = document.createElement('div');
          av.className = 'members-person-av';
          av.textContent = initials(name);
          var nm = document.createElement('span');
          nm.className = 'members-person-name';
          var isYou = state.me && m.user_id === state.me.user_id;
          nm.textContent = name + (isYou ? ' (You)' : '');
          var sub = document.createElement('span');
          sub.className = 'members-person-name';
          sub.style.cssText = 'color:#6b7382;font-size:12.5px;margin-left:8px';
          sub.textContent = peopleRoleLabel(m);
          row.appendChild(av); row.appendChild(nm); row.appendChild(sub);
          peopleList.appendChild(row);
        });
        var emptyP = $('membersPeopleEmpty');
        if (emptyP) emptyP.hidden = shownPeople > 0;
      }
      var pc = $('membersPeopleCount');
      if (pc) pc.textContent = String(Object.keys(peopleInChannel).length);
      return API.listConversationAgents(state.workspace.id, state.activeChannelId)
        .then(function (links) {
          membersLinkedAgents = {};
          (links || []).forEach(function (l) { membersLinkedAgents[l.agent_id] = l; });
          var ac = $('membersAgentsCount');
          if (ac) ac.textContent = String(Object.keys(membersLinkedAgents).length);
          renderMembersAgentsLiveList(query);
          renderMembersStackLive();
        })
        .catch(function () { renderMembersAgentsLiveList(query); });
    }).catch(function () {});
  }
  function renderMembersAgentsLiveList(query) {
    var list = $('membersAgentsList');
    if (!list) return;
    list.innerHTML = '';
    var shown = 0;
    state.agents.forEach(function (agent) {
      if (query && agent.name.toLowerCase().indexOf(query) === -1) return;
      shown++;
      var linked = !!membersLinkedAgents[agent.id];
      var row = document.createElement('button');
      row.type = 'button';
      row.className = 'members-agent-row' + (linked ? ' sel' : '');
      row.setAttribute('aria-pressed', linked ? 'true' : 'false');
      row.setAttribute('aria-label', (linked ? 'Remove ' : 'Add ') + agent.name + ' from this channel');
      var av = document.createElement('span');
      av.className = 'members-agent-av';
      var memImg = characterImg(agent);
      if (memImg) {
        av.innerHTML = '<img class="agent-avatar-img" src="' + memImg + '" alt="">';
      } else {
        av.textContent = initials(agent.name);
      }
      av.style.cssText = 'background:' + (agent.profile_color || '#7c5cff') + '33;border:2px solid ' + (agent.profile_color || '#7c5cff') + ';border-radius:50%;overflow:hidden;display:grid;place-items:center;font-weight:700;font-size:13px';
      var text = document.createElement('span');
      text.className = 'members-agent-text';
      var nm = document.createElement('span');
      nm.className = 'members-agent-name';
      nm.textContent = agent.name;
      var sub = document.createElement('span');
      sub.className = 'members-agent-sub';
      sub.textContent = linked ? 'In this channel · @' + agent.slug : 'Available to add · @' + agent.slug;
      text.appendChild(nm);
      text.appendChild(document.createElement('br'));
      text.appendChild(sub);
      var check = document.createElement('span');
      check.className = 'members-check' + (linked ? ' on' : '');
      check.textContent = linked ? '✓' : '';
      row.appendChild(av); row.appendChild(text); row.appendChild(check);
      row.addEventListener('click', function () {
        if (!state.activeChannelId) return;
        if (linked) {
          API.unlinkAgent(state.workspace.id, state.activeChannelId, agent.id)
            .then(function () { toast(agent.name + ' removed from this channel'); refreshMembersModalLive(); })
            .catch(function (err) { toast(err.message); });
        } else {
          API.linkAgent(state.workspace.id, state.activeChannelId, { agent_id: agent.id, respond_mode: 'mention' })
            .then(function () { toast(agent.name + ' added — mention @' + agent.slug + ' to invoke it'); refreshMembersModalLive(); })
            .catch(function (err) { toast(err.message); });
        }
      });
      list.appendChild(row);
    });
    var empty = $('membersAgentsEmpty');
    if (empty) empty.hidden = shown > 0;
    var hint = list.parentNode ? list.parentNode.querySelector('.members-hint') : null;
    if (hint) {
      hint.textContent = Object.keys(membersLinkedAgents).length > 0
        ? 'Choose the agents available in this conversation.'
        : 'You can add agents from the agent roster.';
    }
  }
  function renderMembersStackLive() {
    var stack = $('membersStack');
    if (!stack) return;
    stack.innerHTML = '';
    var person = document.createElement('span');
    person.className = 'stack-av';
    person.textContent = state.me ? initials(state.me.display_name) : 'Y';
    stack.appendChild(person);
    Object.keys(membersLinkedAgents).forEach(function (agentId) {
      var agent = state.agents.filter(function (a) { return a.id === agentId; })[0];
      if (!agent) return;
      var av = document.createElement('span');
      av.className = 'stack-av';
      var stackImg = characterImg(agent);
      if (stackImg) {
        av.innerHTML = '<img class="agent-avatar-img" src="' + stackImg + '" alt="">';
      } else {
        av.textContent = initials(agent.name);
      }
      av.title = agent.name;
      stack.appendChild(av);
    });
  }

  function wireCreateMenuLive() {
    // One capture-phase document handler runs BEFORE the page's own
    // (toast-only) handlers, so Browse / Add agents / Add people / DM /
    // Routine / rail-Create never double-fire.
    document.addEventListener('click', function (e) {
      var railCreate = e.target.closest ? e.target.closest('.rail-item[data-rail="create"]') : null;
      if (railCreate) {
        e.preventDefault(); e.stopPropagation();
        var menu = $('createMenu');
        if (menu && !menu.hidden) closeCreateMenu();
        else openCreateMenuFrom(railCreate);
        return;
      }
      var item = e.target.closest ? e.target.closest('.create-item') : null;
      if (item && $('createMenu') && $('createMenu').contains(item)) {
        var kind = item.getAttribute('data-create');
        if (kind === 'DM') { e.preventDefault(); e.stopPropagation(); closeCreateMenu(); openDmPicker(); return; }
        if (kind === 'Routine') { e.preventDefault(); e.stopPropagation(); closeCreateMenu(); openRoutine(); return; }
        if (kind === 'Agent') { e.preventDefault(); e.stopPropagation(); closeCreateMenu(); openAgentViewLive(); return; }
        if (kind === 'Channel') { e.preventDefault(); e.stopPropagation(); closeCreateMenu(); openChannelModalLive(); return; }
      }
      var addPeople = e.target.closest ? e.target.closest('#membersAddPeopleBtn') : null;
      if (addPeople) { e.preventDefault(); e.stopPropagation(); openPeople(); return; }
      var plus = e.target.closest ? e.target.closest('.plus-btn') : null;
      if (plus) {
        var card = plus.closest('.action-card');
        var titleEl = card ? card.querySelector('.card-title') : null;
        var title = titleEl ? titleEl.textContent.trim() : '';
        if (title === 'Browse channels') { e.preventDefault(); e.stopPropagation(); openBrowse(); return; }
        if (title === 'Add agents') { e.preventDefault(); e.stopPropagation(); openMembersModalLive('Agents'); return; }
        if (title === 'Add people') { e.preventDefault(); e.stopPropagation(); openMembersModalLive('People'); return; }
      }
      var cardElse = e.target.closest ? e.target.closest('.action-card') : null;
      if (cardElse && !e.target.closest('.plus-btn')) {
        var t2 = cardElse.querySelector('.card-title');
        var title2 = t2 ? t2.textContent.trim() : '';
        if (title2 === 'Browse channels') openBrowse();
        else if (title2 === 'Add agents') openMembersModalLive('Agents');
        else if (title2 === 'Add people') openMembersModalLive('People');
      }
      var newDm = e.target.closest ? e.target.closest('[data-section] [aria-label="New direct message"]') : null;
      if (newDm) { e.preventDefault(); e.stopPropagation(); openDmPicker(); }
    }, true);

    // Browse dialog wiring.
    var browseClose = $('browseClose');
    if (browseClose) browseClose.addEventListener('click', function () { closeDialog('browseBackdrop'); });
    var browseBackdrop = $('browseBackdrop');
    if (browseBackdrop) browseBackdrop.addEventListener('click', function (e) { if (e.target === browseBackdrop) closeDialog('browseBackdrop'); });
    var browseSearch = $('browseSearch');
    if (browseSearch) browseSearch.addEventListener('input', renderBrowse);
    document.querySelectorAll('.browse-filter').forEach(function (btn) {
      btn.addEventListener('click', function () {
        browseFilter = btn.getAttribute('data-filter') || 'all';
        document.querySelectorAll('.browse-filter').forEach(function (b) { b.classList.toggle('active', b === btn); });
        renderBrowse();
      });
    });
    var browseCreate = $('browseCreateBtn');
    if (browseCreate) browseCreate.addEventListener('click', function () {
      closeCreateMenu();
      closeDialog('browseBackdrop');
      openChannelModalLive();
    });

    // DM dialog wiring.
    var dmClose = $('dmClose');
    if (dmClose) dmClose.addEventListener('click', function () { closeDialog('dmBackdrop'); });
    var dmBackdrop = $('dmBackdrop');
    if (dmBackdrop) dmBackdrop.addEventListener('click', function (e) { if (e.target === dmBackdrop) closeDialog('dmBackdrop'); });
    var dmSearch = $('dmSearch');
    if (dmSearch) dmSearch.addEventListener('input', renderDmPeople);

    // Routine dialog wiring.
    var routineClose = $('routineClose');
    if (routineClose) routineClose.addEventListener('click', function () { closeDialog('routineBackdrop'); });
    var routineBackdrop = $('routineBackdrop');
    if (routineBackdrop) routineBackdrop.addEventListener('click', function (e) { if (e.target === routineBackdrop) closeDialog('routineBackdrop'); });
    var routineCancel = $('routineCancel');
    if (routineCancel) routineCancel.addEventListener('click', function () { closeDialog('routineBackdrop'); });
    var routineForm = $('routineForm');
    if (routineForm) routineForm.addEventListener('submit', submitRoutine);

    // People dialog wiring.
    var peopleClose = $('peopleClose');
    if (peopleClose) peopleClose.addEventListener('click', function () { closeDialog('peopleBackdrop'); });
    var peopleBackdrop = $('peopleBackdrop');
    if (peopleBackdrop) peopleBackdrop.addEventListener('click', function (e) { if (e.target === peopleBackdrop) closeDialog('peopleBackdrop'); });
    var peopleDone = $('peopleDoneBtn');
    if (peopleDone) peopleDone.addEventListener('click', function () { closeDialog('peopleBackdrop'); refreshMembersModalLive(); });
    var peopleSearch = $('peopleSearch');
    if (peopleSearch) peopleSearch.addEventListener('input', renderPeople);
    var inviteBtn = $('peopleInviteBtn');
    if (inviteBtn) inviteBtn.addEventListener('click', function () {
      var box = $('peopleInviteBox');
      var emailEl = $('peopleInviteEmail');
      var result = $('peopleInviteResult');
      if (!box || box.hidden) { if (box) box.hidden = false; if (emailEl) emailEl.focus(); return; }
      var email = emailEl ? emailEl.value.trim() : '';
      if (!email || email.indexOf('@') === -1) { if (result) result.textContent = 'Enter a valid email address.'; return; }
      API.createInvitation(state.workspace.id, { email: email, role: 'member' })
        .then(function (created) {
          if (result) result.textContent = 'Invite created for ' + email + '. Share this accept token with them: ' + (created.token || '');
          toast('Invitation created for ' + email);
          if (emailEl) emailEl.value = '';
        })
        .catch(function (err) { if (result) result.textContent = err.message; });
    });

    // Members modal: live refresh after page renders its (mock) lists.
    var membersSearchEl = $('membersSearch');
    if (membersSearchEl) membersSearchEl.addEventListener('input', function () { setTimeout(refreshMembersModalLive, 0); });
    var peopleTab = $('membersPeopleTab');
    if (peopleTab) peopleTab.addEventListener('click', function () { setTimeout(refreshMembersModalLive, 0); }, true);
    var agentsTab = $('membersAgentsTab');
    if (agentsTab) agentsTab.addEventListener('click', function () { setTimeout(refreshMembersModalLive, 0); }, true);

    // "New agent" / "Create an agent" shortcuts open the same page live.
    ['yourAgentsNewBtn', 'membersCreateAgentBtn'].forEach(function (id) {
      var btnx = $(id);
      if (btnx) btnx.addEventListener('click', function () { openAgentViewLive(); }, true);
    });

    // Escape closes the new dialogs (page handler only knows its own).
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      ['browseBackdrop', 'dmBackdrop', 'routineBackdrop', 'peopleBackdrop'].forEach(function (id) { closeDialog(id); });
    });
  }

  // Exposed for later phases / debugging.
  window.AgentArenaLive = {
    state: state,
    openChannel: openChannel,
    loadTasks: loadTasks,
    loadBrain: loadBrain,
    refreshMembersModal: refreshMembersModal,
    refreshMembersModalLive: refreshMembersModalLive,
    openBrowse: openBrowse,
    openDmPicker: openDmPicker,
    openRoutine: openRoutine,
    openPeople: openPeople,
    navBack: function () { navGo(-1); },
    navForward: function () { navGo(1); },
    navHistory: function () { return navHistory.slice(); },
    // Debug hook: show a file on the work board the same way a finished run
    // does, so the board can be checked without re-running an agent.
    showBoardFile: function (attId) {
      var found = null;
      state.messages.forEach(function (m) {
        (m.attachments || []).forEach(function (a) { if (a && String(a.id) === String(attId)) found = a; });
      });
      if (!found) return false;
      workBoard.runId = workBoard.runId || 'debug-board';
      var agent = agentById(workBoard.agentId) || (state.agents || [])[0] || null;
      workBoardShowDoc(found, agent);
      showSidePane('board');
      return true;
    },
  };
})();
