/*
 * AgentArena API client.
 *
 * Talks to the Phase 2-9 FastAPI backend. In dev the backend runs on
 * http://localhost:8000 (AUTH_MODE=disabled). When deployed, set
 * window.AGENTARENA_API_BASE before this script loads, or edit DEFAULT_BASE.
 *
 * The backend's security model: the existing auth provider supplies identity.
 * For local dev the backend accepts AUTH_MODE=disabled (no login). When a
 * real provider is configured, pass a bearer token via setToken().
 */
(function () {
  'use strict';

  var DEFAULT_BASE = 'http://localhost:8000/api/v1';
  var base = (window.AGENTARENA_API_BASE || DEFAULT_BASE).replace(/\/$/, '');
  var wsBase = base.replace(/^http/, 'ws').replace(/\/api\/v1$/, '');

  var authToken = window.AGENTARENA_AUTH_TOKEN || null;
  if (!authToken) {
    try { authToken = localStorage.getItem('aa.authToken') || null; } catch (e) {}
  }
  var workspaceId = null;

  function setToken(token) {
    authToken = token || null;
    try {
      if (authToken) localStorage.setItem('aa.authToken', authToken);
      else localStorage.removeItem('aa.authToken');
    } catch (e) {}
  }
  function getToken() { return authToken; }
  function setWorkspace(id) { workspaceId = id || null; try { localStorage.setItem('aa.workspaceId', workspaceId || ''); } catch (e) {} }
  function getWorkspace() {
    if (workspaceId) return workspaceId;
    try { return localStorage.getItem('aa.workspaceId') || null; } catch (e) { return null; }
  }

  function apiError(status, body) {
    var message = 'Request failed (' + status + ')';
    try {
      if (body && body.error && body.error.message) message = body.error.message;
      else if (body && body.detail) message = String(body.detail);
    } catch (e) {}
    var err = new Error(message);
    err.status = status;
    err.body = body;
    return err;
  }

  function request(method, path, opts) {
    opts = opts || {};
    var url = base + path;
    var headers = { 'Accept': 'application/json' };
    if (authToken) headers['Authorization'] = 'Bearer ' + authToken;
    var init = { method: method, headers: headers };
    if (opts.body !== undefined && opts.body !== null) {
      if (opts.formData) {
        init.body = opts.body;
      } else {
        headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(opts.body);
      }
    }
    return fetch(url, init).then(function (resp) {
      return resp.text().then(function (text) {
        var data = null;
        if (text) { try { data = JSON.parse(text); } catch (e) { data = text; } }
        if (!resp.ok) throw apiError(resp.status, data);
        return data;
      });
    });
  }

  function emitSse(text, onEvent) {
    // Parse one SSE block (or a whole body) and forward each data event.
    String(text || '').split(/\r?\n/).forEach(function (line) {
      if (line.indexOf('data:') !== 0) return;
      var payload = line.slice(5).trim();
      if (!payload) return;
      var event = null;
      try { event = JSON.parse(payload); } catch (e) { return; }
      if (event && typeof onEvent === 'function') onEvent(event);
    });
  }

  function qs(params) {
    if (!params) return '';
    var parts = [];
    Object.keys(params).forEach(function (k) {
      var v = params[k];
      if (v === undefined || v === null || v === '') return;
      parts.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
    });
    return parts.length ? '?' + parts.join('&') : '';
  }

  function wsUrl(workspaceId, conversationId) {
    var url = wsBase + '/api/v1/workspaces/' + encodeURIComponent(workspaceId) + '/ws';
    var parts = [];
    if (conversationId) parts.push('conversation_id=' + encodeURIComponent(conversationId));
    if (authToken) parts.push('access_token=' + encodeURIComponent(authToken));
    return url + (parts.length ? '?' + parts.join('&') : '');
  }

  // ---------------- typed helpers ----------------
  var api = {
    base: base,
    setToken: setToken,
    getToken: getToken,
    setWorkspace: setWorkspace,
    getWorkspace: getWorkspace,
    wsUrl: wsUrl,
    request: request,

    health: function () { return fetch(base.replace(/\/api\/v1$/, '') + '/health').then(function (r) { return r.json(); }); },

    // Workspaces
    listWorkspaces: function () { return request('GET', '/workspaces'); },
    createWorkspace: function (name) { return request('POST', '/workspaces', { body: { name: name } }); },
    getWorkspaceById: function (id) { return request('GET', '/workspaces/' + id); },
    listMembers: function (ws) { return request('GET', '/workspaces/' + ws + '/members'); },
    listActivity: function (ws, limit) { return request('GET', '/workspaces/' + ws + '/activity' + qs({ limit: limit })); },

    // Channels / conversations
    listChannels: function (ws) { return request('GET', '/workspaces/' + ws + '/channels'); },
    listConversations: function (ws) { return request('GET', '/workspaces/' + ws + '/conversations'); },
    createChannel: function (ws, payload) { return request('POST', '/workspaces/' + ws + '/channels', { body: payload }); },
    getChannel: function (ws, id) { return request('GET', '/workspaces/' + ws + '/channels/' + id); },
    joinChannel: function (ws, id) { return request('POST', '/workspaces/' + ws + '/channels/' + id + '/join'); },
    listConversationMembers: function (ws, conv) { return request('GET', '/workspaces/' + ws + '/conversations/' + conv + '/members'); },

    // Messages
    listMessages: function (ws, conv, params) { return request('GET', '/workspaces/' + ws + '/conversations/' + conv + '/messages' + qs(params)); },
    createMessage: function (ws, conv, body, extra) {
      var payload;
      if (body && typeof body === 'object') {
        payload = Object.assign({}, body);
      } else {
        payload = { body: body };
      }
      if (extra) Object.keys(extra).forEach(function (k) { payload[k] = extra[k]; });
      return request('POST', '/workspaces/' + ws + '/conversations/' + conv + '/messages', { body: payload });
    },
    listPinned: function (ws, conv) { return request('GET', '/workspaces/' + ws + '/conversations/' + conv + '/messages/pinned'); },
    listThread: function (ws, conv, msg) { return request('GET', '/workspaces/' + ws + '/conversations/' + conv + '/messages/' + msg + '/thread'); },
    getMessage: function (ws, conv, msg) { return request('GET', '/workspaces/' + ws + '/conversations/' + conv + '/messages/' + msg); },
    pinMessage: function (ws, conv, msg) { return request('POST', '/workspaces/' + ws + '/conversations/' + conv + '/messages/' + msg + '/pin'); },
    unpinMessage: function (ws, conv, msg) { return request('POST', '/workspaces/' + ws + '/conversations/' + conv + '/messages/' + msg + '/unpin'); },

    // Tasks / projects
    listProjects: function (ws) { return request('GET', '/workspaces/' + ws + '/projects'); },
    createProject: function (ws, name) { return request('POST', '/workspaces/' + ws + '/projects', { body: { name: name } }); },
    listTasks: function (ws, params) { return request('GET', '/workspaces/' + ws + '/tasks' + qs(params)); },
    createTask: function (ws, payload) { return request('POST', '/workspaces/' + ws + '/tasks', { body: payload }); },
    updateTask: function (ws, id, payload) { return request('PATCH', '/workspaces/' + ws + '/tasks/' + id, { body: payload }); },
    getTask: function (ws, id) { return request('GET', '/workspaces/' + ws + '/tasks/' + id); },

    // Agents
    listAgents: function (ws, activeOnly) { return request('GET', '/workspaces/' + ws + '/agents' + qs(activeOnly ? { active_only: true } : null)); },
    createAgent: function (ws, payload) { return request('POST', '/workspaces/' + ws + '/agents', { body: payload }); },
    updateAgent: function (ws, id, payload) { return request('PATCH', '/workspaces/' + ws + '/agents/' + id, { body: payload }); },
    deleteAgent: function (ws, id) { return request('DELETE', '/workspaces/' + ws + '/agents/' + id); },
    invokeAgent: function (ws, agentId, payload) { return request('POST', '/workspaces/' + ws + '/agents/' + agentId + '/invoke', { body: payload }); },
    cancelAgentRun: function (ws, runId) { return request('POST', '/workspaces/' + ws + '/agent-runs/' + runId + '/cancel'); },
    listAgentRuns: function (ws, opts) { return request('GET', '/workspaces/' + ws + '/agent-runs' + qs(opts || null)); },
    listApprovals: function (ws, opts) { return request('GET', '/workspaces/' + ws + '/automations/approvals' + qs(opts || null)); },
    decideApproval: function (ws, executionId, approve, note) {
      return request('POST', '/workspaces/' + ws + '/automations/executions/' + executionId + '/decide', {
        body: { approve: !!approve, note: note || '' },
      });
    },
    listSchedules: function (ws) { return request('GET', '/workspaces/' + ws + '/schedules'); },
    createSchedule: function (ws, payload) { return request('POST', '/workspaces/' + ws + '/schedules', { body: payload }); },
    updateSchedule: function (ws, id, payload) { return request('PATCH', '/workspaces/' + ws + '/schedules/' + id, { body: payload }); },
    deleteSchedule: function (ws, id) { return request('DELETE', '/workspaces/' + ws + '/schedules/' + id); },
    runScheduleNow: function (ws, id) { return request('POST', '/workspaces/' + ws + '/schedules/' + id + '/run'); },

    // Inbox: the connected mailbox, read in the app (not just agent tools).
    mailFolders: function (ws) { return request('GET', '/workspaces/' + ws + '/mail/folders'); },
    mailThreads: function (ws, opts) { return request('GET', '/workspaces/' + ws + '/mail/messages' + qs(opts || null)); },
    mailMessage: function (ws, id) { return request('GET', '/workspaces/' + ws + '/mail/messages/' + encodeURIComponent(id)); },
    markMailRead: function (ws, id) { return request('POST', '/workspaces/' + ws + '/mail/messages/' + encodeURIComponent(id) + '/read'); },
    listConversationAgents: function (ws, conv) { return request('GET', '/workspaces/' + ws + '/conversations/' + conv + '/agents'); },
    linkAgent: function (ws, conv, payload) { return request('POST', '/workspaces/' + ws + '/conversations/' + conv + '/agents', { body: payload }); },
    llmStatus: function (ws) { return request('GET', '/workspaces/' + ws + '/llm/status'); },

    // Agent computers (Phase 11): one Browser Use cloud browser per agent.
    computersStatus: function () { return request('GET', '/computers/status'); },
    getAgentComputer: function (ws, agentId) { return request('GET', '/workspaces/' + ws + '/agents/' + agentId + '/computer'); },
    startAgentComputer: function (ws, agentId) { return request('POST', '/workspaces/' + ws + '/agents/' + agentId + '/computer/start'); },
    stopAgentComputer: function (ws, agentId) { return request('POST', '/workspaces/' + ws + '/agents/' + agentId + '/computer/stop'); },
    getComputerAutoStart: function (ws) { return request('GET', '/workspaces/' + ws + '/computer-autostart'); },
    setComputerAutoStart: function (ws, enabled) { return request('PUT', '/workspaces/' + ws + '/computer-autostart', { body: { auto_start_computers: !!enabled } }); },
    createDM: function (ws, userId) { return request('POST', '/workspaces/' + ws + '/conversations/dm', { body: { user_id: userId } }); },
    addConversationMembers: function (ws, conv, userIds) { return request('POST', '/workspaces/' + ws + '/conversations/' + conv + '/members', { body: { user_ids: userIds } }); },
    unlinkAgent: function (ws, conv, agentId) { return request('DELETE', '/workspaces/' + ws + '/conversations/' + conv + '/agents/' + agentId); },
    createInvitation: function (ws, payload) { return request('POST', '/workspaces/' + ws + '/invitations', { body: payload }); },
    listInvitations: function (ws) { return request('GET', '/workspaces/' + ws + '/invitations'); },
    listAutomations: function (ws) { return request('GET', '/workspaces/' + ws + '/automations'); },
    createAutomation: function (ws, payload) { return request('POST', '/workspaces/' + ws + '/automations', { body: payload }); },
    triggerAutomation: function (ws, id, event) { return request('POST', '/workspaces/' + ws + '/automations/' + id + '/trigger', { body: { event: event || {} } }); },
    automationCatalog: function () { return request('GET', '/automations/catalog'); },


    // Company Brain
    listDocuments: function (ws, params) { return request('GET', '/workspaces/' + ws + '/documents' + qs(params)); },
    uploadDocument: function (ws, file, meta) {
      var fd = new FormData();
      fd.append('file', file);
      if (meta && meta.title) fd.append('title', meta.title);
      if (meta && meta.folder) fd.append('folder', meta.folder);
      if (meta && meta.tags) fd.append('tags', meta.tags.join(','));
      if (meta && meta.scope) fd.append('scope', meta.scope);
      return request('POST', '/workspaces/' + ws + '/documents', { body: fd, formData: true });
    },
    createTextDocument: function (ws, payload) { return request('POST', '/workspaces/' + ws + '/documents/text', { body: payload }); },
    deleteDocument: function (ws, id) { return request('DELETE', '/workspaces/' + ws + '/documents/' + id); },
    brainStatus: function (ws) { return request('GET', '/workspaces/' + ws + '/brain/status'); },
    brainGraph: function (ws, limit) { return request('GET', '/workspaces/' + ws + '/brain/graph' + qs({ limit: limit })); },
    brainSearch: function (ws, q, mode) { return request('GET', '/workspaces/' + ws + '/brain/search' + qs({ q: q, mode: mode })); },
    // Company-policy store + assistant chat (its own Brain scope).
    listPolicyDocuments: function (ws) { return request('GET', '/workspaces/' + ws + '/brain/policy/documents'); },
    policyChat: function (ws, message, history) {
      return request('POST', '/workspaces/' + ws + '/brain/policy/chat', { body: { message: message, history: history || [] } });
    },
    assistantChatHistory: function (ws) { return request('GET', '/workspaces/' + ws + '/brain/policy/chat/history'); },
    clearAssistantChat: function (ws) { return request('DELETE', '/workspaces/' + ws + '/brain/policy/chat/history'); },
    // Streams the answer as SSE events (sources / delta / done / error).
    // onEvent gets each parsed event; returns a promise resolved at the end.
    policyChatStream: function (ws, message, history, onEvent) {
      var url = base + '/workspaces/' + ws + '/brain/policy/chat/stream';
      var headers = { 'Content-Type': 'application/json', 'Accept': 'text/event-stream' };
      if (authToken) headers['Authorization'] = 'Bearer ' + authToken;
      return fetch(url, {
        method: 'POST',
        headers: headers,
        body: JSON.stringify({ message: message, history: history || [] }),
      }).then(function (resp) {
        if (!resp.ok) {
          return resp.text().then(function (text) {
            var data = null;
            try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
            throw apiError(resp.status, data);
          });
        }
        if (!resp.body || !resp.body.getReader) {
          // No stream support: fall back to reading the whole body at once.
          return resp.text().then(function (text) { emitSse(text, onEvent); });
        }
        var reader = resp.body.getReader();
        var decoder = new TextDecoder();
        var buffer = '';
        function pump() {
          return reader.read().then(function (step) {
            if (step.done) {
              if (buffer.trim()) emitSse(buffer, onEvent);
              return;
            }
            buffer += decoder.decode(step.value, { stream: true });
            var idx;
            while ((idx = buffer.indexOf('\n\n')) !== -1) {
              emitSse(buffer.slice(0, idx), onEvent);
              buffer = buffer.slice(idx + 2);
            }
            return pump();
          });
        }
        return pump();
      });
    },

    // Analytics + automations + integrations (status reads)
    analyticsOverview: function (ws, params) { return request('GET', '/workspaces/' + ws + '/analytics/overview' + qs(params)); },
    automationStatus: function (ws) { return request('GET', '/workspaces/' + ws + '/automations/status'); },
    listIntegrations: function (ws) { return request('GET', '/workspaces/' + ws + '/integrations'); },
    integrationProviders: function () { return request('GET', '/integrations/providers'); },
    startOAuth: function (ws, provider, frontendRedirect) {
      return request('POST', '/workspaces/' + ws + '/integrations/oauth/' + provider + '/start', {
        frontend_redirect: frontendRedirect || '',
      });
    },
    deleteIntegration: function (ws, integrationId) {
      return request('DELETE', '/workspaces/' + ws + '/integrations/' + integrationId);
    },

    // Users (names for authorship display). Best-effort via members list.
  };

  window.AgentArenaAPI = api;
})();
