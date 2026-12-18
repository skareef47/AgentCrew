(function () {
  var toast = document.getElementById('toast');
  var toastTimer = null;
  function showToast(msg) {
    toast.textContent = msg;
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.classList.remove('show'); }, 2600);
  }

  // Tabs
  var tabs = document.querySelectorAll('.tab');
  var messagesPane = document.getElementById('messagesPane');
  var boardsPane = document.getElementById('boardsPane');
  var filesPane = document.getElementById('filesPane');
  var pinnedPane = document.getElementById('pinnedPane');
  var tasksPane = document.getElementById('tasksPane');
  var digestPane = document.getElementById('digestPane');
  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () {
      tabs.forEach(function (t) { t.classList.remove('active'); });
      tab.classList.add('active');
      var name = tab.dataset.tab;
      if (messagesPane) messagesPane.hidden = name !== 'Messages';
      if (boardsPane) boardsPane.hidden = name !== 'Boards';
      if (filesPane) filesPane.hidden = name !== 'Files';
      if (pinnedPane) pinnedPane.hidden = name !== 'Pinned';
      if (tasksPane) tasksPane.hidden = name !== 'Tasks';
      if (digestPane) digestPane.hidden = name !== 'Digest';
    });
  });

  // Collapsible sidebar sections
  document.querySelectorAll('[data-section]').forEach(function (sec) {
    var head = sec.querySelector('.collapse-head');
    if (head) head.addEventListener('click', function () { sec.classList.toggle('closed'); });
  });

  // Placeholder actions with friendly feedback
  function bind(id, msg) {
    var el = document.getElementById(id);
    if (el) el.addEventListener('click', function () { showToast(msg); });
  }
  bind('pinAgentBtn', 'Pin an agent to keep it here');

  // Create dropdown menu — fixed overlay so it floats on top of Channels/main panel
  var createBtn = document.getElementById('createBtn');
  var createMenu = document.getElementById('createMenu');

  function placeCreateMenu() {
    if (!createBtn || !createMenu) return;
    var row = createBtn.closest('.create-row');
    var r = (row || createBtn).getBoundingClientRect();
    var menuW = Math.min(288, window.innerWidth - 32);
    var left = Math.max(12, Math.min(r.left, window.innerWidth - menuW - 12));
    var top = r.bottom + 8;
    createMenu.style.width = menuW + 'px';
    createMenu.style.left = left + 'px';
    createMenu.style.top = top + 'px';
  }

  function setCreateOpen(open) {
    if (!createMenu || !createBtn) return;
    if (open) placeCreateMenu();
    createMenu.hidden = !open;
    createBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  function isCreateOpen() {
    return createMenu && !createMenu.hidden;
  }

  if (createBtn) {
    createBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      setCreateOpen(!isCreateOpen());
    });
  }

  if (createMenu) {
    createMenu.addEventListener('click', function (e) {
      var item = e.target.closest('.create-item');
      if (!item) return;
      e.stopPropagation();
      setCreateOpen(false);
      var kind = item.dataset.create || 'Item';
      if (kind === 'Channel') {
        openChannelModal();
        return;
      }
      if (kind === 'Agent') {
        openAgentView();
        return;
      }
      var msgs = {
        DM: 'Create DM — message someone directly',
        Routine: 'Create Routine — schedule recurring work'
      };
      showToast(msgs[kind] || ('Create ' + kind + ' — coming soon'));
    });
  }

  document.addEventListener('click', function (e) {
    if (!isCreateOpen()) return;
    if (createBtn && createBtn.contains(e.target)) return;
    if (createMenu && createMenu.contains(e.target)) return;
    setCreateOpen(false);
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      if (typeof closeYourAgentsModal === 'function' && isYourAgentsModalOpen()) closeYourAgentsModal();
      else if (typeof closeMembersModal === 'function' && isMembersModalOpen()) closeMembersModal();
      else if (isChannelModalOpen()) closeChannelModal();
      else setCreateOpen(false);
    }
  });
  window.addEventListener('resize', function () {
    if (isCreateOpen()) placeCreateMenu();
  });

  // Create a channel modal
  var channelBackdrop = document.getElementById('channelModalBackdrop');
  var channelCard = channelBackdrop ? channelBackdrop.querySelector('.modal-card') : null;
  var channelClose = document.getElementById('channelModalClose');
  var channelCancel = document.getElementById('channelCancel');
  var channelForm = document.getElementById('channelForm');
  var channelName = document.getElementById('channelName');
  var channelDesc = document.getElementById('channelDesc');
  var typeGroup = document.getElementById('typeGroup');
  var visibilityGroup = document.getElementById('visibilityGroup');

  function isChannelModalOpen() {
    return channelBackdrop && !channelBackdrop.hidden;
  }

  function openChannelModal() {
    if (!channelBackdrop) return;
    channelBackdrop.hidden = false;
    if (channelName) channelName.focus();
  }

  function closeChannelModal() {
    if (!channelBackdrop) return;
    channelBackdrop.hidden = true;
  }

  if (channelClose) channelClose.addEventListener('click', closeChannelModal);
  if (channelCancel) channelCancel.addEventListener('click', closeChannelModal);
  if (channelBackdrop) {
    channelBackdrop.addEventListener('click', function (e) {
      if (e.target === channelBackdrop) closeChannelModal();
    });
  }
  if (channelCard) {
    channelCard.addEventListener('keydown', function (e) {
      if (e.key === 'Tab') {
        var focusable = channelCard.querySelectorAll('button, input');
        if (!focusable.length) return;
        var first = focusable[0];
        var last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    });
  }

  function bindSegmented(group) {
    if (!group) return;
    group.addEventListener('click', function (e) {
      var btn = e.target.closest('.seg-btn');
      if (!btn) return;
      group.querySelectorAll('.seg-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
    });
  }
  bindSegmented(typeGroup);
  bindSegmented(visibilityGroup);

  function segValue(group) {
    if (!group) return '';
    var active = group.querySelector('.seg-btn.active');
    return active ? active.dataset.value : '';
  }

  if (channelName) {
    channelName.addEventListener('input', function () {
      channelName.classList.remove('error');
    });
  }

  if (channelForm) {
    channelForm.addEventListener('submit', function (e) {
      e.preventDefault();
      var name = channelName ? channelName.value.trim() : '';
      if (!name) {
        if (channelName) {
          channelName.classList.add('error');
          channelName.focus();
        }
        showToast('Enter a channel name to continue');
        return;
      }
      var desc = channelDesc ? channelDesc.value.trim() : '';
      closeChannelModal();
      showToast('Channel “' + name + '” (' + segValue(typeGroup) + ' · ' + segValue(visibilityGroup) + ')' +
        (desc ? ' — ' + desc : ' — created') + ' is next in AgentCrew');
      channelForm.reset();
      if (typeGroup) {
        typeGroup.querySelectorAll('.seg-btn').forEach(function (b, i) { b.classList.toggle('active', i === 0); });
      }
      if (visibilityGroup) {
        visibilityGroup.querySelectorAll('.seg-btn').forEach(function (b, i) { b.classList.toggle('active', i === 0); });
      }
    });
  }

  // ---- Channel members modal ----
  var membersBtn = document.getElementById('membersBtn');
  var membersBackdrop = document.getElementById('membersBackdrop');
  var membersCard = membersBackdrop ? membersBackdrop.querySelector('.modal-card') : null;
  var membersCloseBtn = document.getElementById('membersClose');
  var membersPeopleTab = document.getElementById('membersPeopleTab');
  var membersAgentsTab = document.getElementById('membersAgentsTab');
  var membersPeoplePaneEl = document.getElementById('membersPeoplePane');
  var membersAgentsPaneEl = document.getElementById('membersAgentsPane');
  var membersSearchInput = document.getElementById('membersSearch');
  var membersPeopleList = document.getElementById('membersPeopleList');
  var membersAgentsList = document.getElementById('membersAgentsList');
  var membersPeopleEmpty = document.getElementById('membersPeopleEmpty');
  var membersAgentsEmpty = document.getElementById('membersAgentsEmpty');
  var membersStack = document.getElementById('membersStack');
  var membersPeopleCount = document.getElementById('membersPeopleCount');
  var membersAgentsCount = document.getElementById('membersAgentsCount');
  var membersAddPeopleBtn = document.getElementById('membersAddPeopleBtn');
  var membersCreateAgentBtn = document.getElementById('membersCreateAgentBtn');
  var membersQuery = '';
  var membersTab = 'People';

  var membersPeople = [
    { name: 'You', initials: 'Y', you: true }
  ];
  // Seeded empty: live.js replaces this with real workspace agents from the
  // API (loadAgents). No invented agents are shown before that loads.
  var membersAgents = [];

  function characterByName(name) {
    for (var i = 0; i < CHARACTERS.length; i++) {
      if (CHARACTERS[i].name === name) return CHARACTERS[i];
    }
    return CHARACTERS[0];
  }

  function renderMembersStack() {
    if (!membersStack) return;
    membersStack.innerHTML = '';
    var person = document.createElement('span');
    person.className = 'stack-av';
    person.textContent = 'Y';
    membersStack.appendChild(person);
    membersAgents.forEach(function (a) {
      if (!a.inChannel) return;
      var av = document.createElement('span');
      av.className = 'stack-av';
      av.innerHTML = blobSVG(characterByName(a.character), 'mini');
      membersStack.appendChild(av);
    });
  }

  function renderMembersPeople() {
    if (!membersPeopleList) return;
    membersPeopleList.innerHTML = '';
    var shown = 0;
    membersPeople.forEach(function (p) {
      if (membersQuery && p.name.toLowerCase().indexOf(membersQuery.toLowerCase()) === -1) return;
      shown++;
      var row = document.createElement('div');
      row.className = 'members-person-row';
      var av = document.createElement('div');
      av.className = 'members-person-av';
      av.textContent = p.initials;
      var nm = document.createElement('span');
      nm.className = 'members-person-name';
      nm.textContent = p.name + (p.you ? ' (You)' : '');
      row.appendChild(av);
      row.appendChild(nm);
      membersPeopleList.appendChild(row);
    });
    if (membersPeopleEmpty) membersPeopleEmpty.hidden = shown > 0;
  }

  function renderMembersAgents() {
    if (!membersAgentsList) return;
    membersAgentsList.innerHTML = '';
    var shown = 0;
    membersAgents.forEach(function (a) {
      if (membersQuery && a.name.toLowerCase().indexOf(membersQuery.toLowerCase()) === -1) return;
      shown++;
      var row = document.createElement('button');
      row.type = 'button';
      row.className = 'members-agent-row' + (a.inChannel ? ' sel' : '');
      row.setAttribute('aria-pressed', a.inChannel ? 'true' : 'false');
      row.setAttribute('aria-label', (a.inChannel ? 'Remove ' : 'Add ') + a.name + ' from this channel');
      var av = document.createElement('span');
      av.className = 'members-agent-av';
      av.innerHTML = blobSVG(characterByName(a.character), 'mini');
      var text = document.createElement('span');
      text.className = 'members-agent-text';
      var nm = document.createElement('span');
      nm.className = 'members-agent-name';
      nm.textContent = a.name;
      var sub = document.createElement('span');
      sub.className = 'members-agent-sub';
      sub.textContent = 'Managed by you';
      text.appendChild(nm);
      text.appendChild(document.createElement('br'));
      text.appendChild(sub);
      var check = document.createElement('span');
      check.className = 'members-check' + (a.inChannel ? ' on' : '');
      check.textContent = a.inChannel ? '✓' : '';
      row.appendChild(av);
      row.appendChild(text);
      row.appendChild(check);
      row.addEventListener('click', function () {
        a.inChannel = !a.inChannel;
        renderMembersAgents();
        renderMembersStack();
        updateMembersCounts();
        showToast(a.inChannel
          ? 'Agent “' + a.name + '” added to this channel'
          : 'Agent “' + a.name + '” removed from this channel');
      });
      membersAgentsList.appendChild(row);
    });
    if (membersAgentsEmpty) membersAgentsEmpty.hidden = shown > 0;
  }

  function updateMembersCounts() {
    if (membersPeopleCount) membersPeopleCount.textContent = String(membersPeople.length);
    if (membersAgentsCount) membersAgentsCount.textContent = String(membersAgents.length);
  }

  function setMembersTab(tab) {
    membersTab = tab;
    var isPeople = tab === 'People';
    if (membersPeopleTab) {
      membersPeopleTab.classList.toggle('active', isPeople);
      membersPeopleTab.setAttribute('aria-selected', isPeople ? 'true' : 'false');
    }
    if (membersAgentsTab) {
      membersAgentsTab.classList.toggle('active', !isPeople);
      membersAgentsTab.setAttribute('aria-selected', !isPeople ? 'true' : 'false');
    }
    if (membersPeoplePaneEl) membersPeoplePaneEl.hidden = !isPeople;
    if (membersAgentsPaneEl) membersAgentsPaneEl.hidden = isPeople;
  }
  if (membersPeopleTab) membersPeopleTab.addEventListener('click', function () { setMembersTab('People'); });
  if (membersAgentsTab) membersAgentsTab.addEventListener('click', function () { setMembersTab('Agents'); });

  if (membersSearchInput) {
    membersSearchInput.addEventListener('input', function () {
      membersQuery = membersSearchInput.value.trim();
      renderMembersPeople();
      renderMembersAgents();
    });
  }

  function isMembersModalOpen() {
    return membersBackdrop && !membersBackdrop.hidden;
  }
  function openMembersModal() {
    if (!membersBackdrop) return;
    renderMembersPeople();
    renderMembersAgents();
    renderMembersStack();
    updateMembersCounts();
    membersBackdrop.hidden = false;
    if (membersSearchInput) membersSearchInput.focus();
  }
  function closeMembersModal() {
    if (!membersBackdrop) return;
    membersBackdrop.hidden = true;
  }
  if (membersBtn) membersBtn.addEventListener('click', openMembersModal);
  if (membersCloseBtn) membersCloseBtn.addEventListener('click', closeMembersModal);
  if (membersBackdrop) {
    membersBackdrop.addEventListener('click', function (e) {
      if (e.target === membersBackdrop) closeMembersModal();
    });
  }
  if (membersCard) {
    membersCard.addEventListener('keydown', function (e) {
      if (e.key === 'Tab') {
        var focusable = membersCard.querySelectorAll('button, input');
        if (!focusable.length) return;
        var first = focusable[0];
        var last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    });
  }
  if (membersAddPeopleBtn) membersAddPeopleBtn.addEventListener('click', function () { showToast('Add people — invite by email is coming soon'); });
  if (membersCreateAgentBtn) membersCreateAgentBtn.addEventListener('click', function () {
    closeMembersModal();
    openAgentView();
  });

  // ---- Your agents modal ----
  var yourAgentsBackdrop = document.getElementById('yourAgentsBackdrop');
  var yourAgentsCard = yourAgentsBackdrop ? yourAgentsBackdrop.querySelector('.modal-card') : null;
  var yourAgentsCloseBtn = document.getElementById('yourAgentsClose');
  var yourAgentsNewBtn = document.getElementById('yourAgentsNewBtn');
  var yourAgentsAutoStart = document.getElementById('yourAgentsAutoStart');
  var yourAgentsList = document.getElementById('yourAgentsList');
  var yourAgentsEmpty = document.getElementById('yourAgentsEmpty');

  // Seeded empty: live.js replaces this with real workspace agents.
  var yourAgents = [];

  function renderYourAgents() {
    if (!yourAgentsList) return;
    yourAgentsList.innerHTML = '';
    yourAgents.forEach(function (agent) {
      var row = document.createElement('div');
      row.className = 'your-agent-row';

      var av = document.createElement('span');
      av.className = 'your-agent-av';
      av.innerHTML = blobSVG(characterByName(agent.character), 'mini');
      row.appendChild(av);

      var text = document.createElement('div');
      text.className = 'your-agent-text';
      var agentName = document.createElement('div');
      agentName.className = 'your-agent-name';
      agentName.textContent = agent.name;
      var agentSub = document.createElement('div');
      agentSub.className = 'your-agent-sub';
      agentSub.textContent = agent.job;
      text.appendChild(agentName);
      text.appendChild(agentSub);
      row.appendChild(text);

      var modeBtn = document.createElement('button');
      modeBtn.type = 'button';
      modeBtn.className = 'your-agent-mode' + (agent.mode === 'Manual' ? ' manual' : '');
      modeBtn.textContent = agent.mode;
      modeBtn.addEventListener('click', function () {
        agent.mode = agent.mode === 'Auto' ? 'Manual' : 'Auto';
        renderYourAgents();
        showToast('Agent “' + agent.name + '” is now ' + agent.mode.toLowerCase());
      });
      row.appendChild(modeBtn);

      var editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'your-agent-edit';
      editBtn.textContent = 'Edit';
      editBtn.addEventListener('click', function () {
        showToast('Edit agent “' + agent.name + '” — opening soon');
      });
      row.appendChild(editBtn);

      var unpinBtn = document.createElement('button');
      unpinBtn.type = 'button';
      unpinBtn.className = 'your-agent-unpin';
      unpinBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 17v5"/><path d="M9 3h6l1 7 3 3H5l3-3 1-7z"/><path d="m3 3 18 18"/></svg><span>Unpin</span>';
      unpinBtn.addEventListener('click', function () {
        var idx = yourAgents.indexOf(agent);
        if (idx !== -1) yourAgents.splice(idx, 1);
        renderYourAgents();
        showToast('Agent “' + agent.name + '” unpinned');
      });
      row.appendChild(unpinBtn);

      yourAgentsList.appendChild(row);
    });
    if (yourAgentsEmpty) yourAgentsEmpty.hidden = yourAgents.length !== 0;
  }

  function isYourAgentsModalOpen() {
    return yourAgentsBackdrop && !yourAgentsBackdrop.hidden;
  }

  function openYourAgentsModal() {
    if (!yourAgentsBackdrop) return;
    renderYourAgents();
    yourAgentsBackdrop.hidden = false;
    if (yourAgentsCloseBtn) yourAgentsCloseBtn.focus();
  }

  function closeYourAgentsModal() {
    if (!yourAgentsBackdrop) return;
    yourAgentsBackdrop.hidden = true;
  }

  if (yourAgentsCloseBtn) yourAgentsCloseBtn.addEventListener('click', closeYourAgentsModal);
  if (yourAgentsBackdrop) {
    yourAgentsBackdrop.addEventListener('click', function (e) {
      if (e.target === yourAgentsBackdrop) closeYourAgentsModal();
    });
  }
  if (yourAgentsCard) {
    yourAgentsCard.addEventListener('keydown', function (e) {
      if (e.key === 'Tab') {
        var focusable = yourAgentsCard.querySelectorAll('button, input');
        if (!focusable.length) return;
        var first = focusable[0];
        var last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    });
  }
  if (yourAgentsNewBtn) yourAgentsNewBtn.addEventListener('click', function () {
    closeYourAgentsModal();
    openAgentView();
  });
  if (yourAgentsAutoStart) {
    yourAgentsAutoStart.addEventListener('change', function () {
      showToast(yourAgentsAutoStart.checked
        ? 'New agents will start in auto in this workspace'
        : 'New agents will start in manual in this workspace');
    });
  }

  // ---- Create an agent view ----
  var channelView = document.getElementById('channelView');
  var agentView = document.getElementById('agentView');
  var agentScroll = document.getElementById('agentScroll');
  var agentForm = document.getElementById('agentForm');
  var agentNameInput = document.getElementById('agentName');
  var agentJobInput = document.getElementById('agentJob');
  var agentPreviewSvg = document.getElementById('agentPreviewSvg');
  var agentPreviewRing = document.getElementById('agentPreviewRing');
  var agentPreviewName = document.getElementById('agentPreviewName');
  var agentPreviewSub = document.getElementById('agentPreviewSub');
  var characterGrid = document.getElementById('characterGrid');
  var colorRow = document.getElementById('colorRow');
  var agentCancelBtn = document.getElementById('agentCancel');
  var agentCreateBtn = document.getElementById('agentCreateBtn');
  var agentPinInput = document.getElementById('agentPin');

  var CHARACTERS = [
    { name: 'Bean', body: '#f0d9c8', belly: '#f7e8d9', dark: '#7a4a2b', accent: '#a9714b', ears: 'antler', img: 'assets/characters/bean.png' },
    { name: 'Bub', body: '#d99a63', belly: '#eec39b', dark: '#6e3d16', accent: '#b07a45', ears: 'bear', img: 'assets/characters/bub.png' },
    { name: 'Leo', body: '#ff9a4d', belly: '#ffb984', dark: '#7a3403', accent: '#ff8a3d', ears: 'tuft', img: 'assets/characters/leo.png' },
    { name: 'Miso', body: '#9b6ef3', belly: '#bfa0f7', dark: '#3d1a78', accent: '#7c4dff', ears: 'cat', img: 'assets/characters/miso.png' },
    { name: 'Nova', body: '#ff8fab', belly: '#ffb3c6', dark: '#8a2440', accent: '#ff6b96', ears: 'bunny', img: 'assets/characters/nova.png' },
    { name: 'Sprout', body: '#69c24a', belly: '#95dd7d', dark: '#1e5610', accent: '#4caf2f', ears: 'sprout', img: 'assets/characters/sprout.png' },
    { name: 'Theo', body: '#5fd3c4', belly: '#a5ecdf', dark: '#17695e', accent: '#3ec6b2', ears: 'antenna', img: 'assets/characters/theo.png' },
    { name: 'Zee', body: '#5b8def', belly: '#93b4f7', dark: '#1d3a78', accent: '#3f74e0', ears: 'round', img: 'assets/characters/zee.png' },
    { name: 'Ziggy', body: '#ffc53d', belly: '#ffd97a', dark: '#7a5200', accent: '#ffb703', ears: 'bunny', img: 'assets/characters/ziggy.png' }
  ];
  var PROFILE_COLORS = [
    { name: 'Charcoal', hex: '#15181d' },
    { name: 'Graphite', hex: '#5f6b82' },
    { name: 'Fern', hex: '#6d8a4f' },
    { name: 'Lagoon', hex: '#3f8a94' },
    { name: 'Iris', hex: '#8f7ccb' },
    { name: 'Slate', hex: '#64748b' }
  ];

  var selectedCharacter = 'Theo';
  var selectedColor = 'Charcoal';

  function blobSVG(c, sizeClass) {
    if (c.img) {
      // A character drawn from its artwork: the card image is cropped to the
      // character itself (the label is the last ~18% of the picture).
      return '<svg viewBox="0 0 64 64" class="' + (sizeClass || '') + '" aria-hidden="true"><image href="' + c.img + '" x="0" y="0" width="64" height="64" preserveAspectRatio="xMidYMid slice"/></svg>';
    }
    var ears = '';
    if (c.ears === 'antler') {
      ears = '<path d="M16 20c-2-6 1-11 5-13M48 20c2-6-1-11-5-13" stroke="' + c.accent + '" stroke-width="3.4" stroke-linecap="round" fill="none"/>';
    } else if (c.ears === 'bear' || c.ears === 'round') {
      ears = '<circle cx="18" cy="20" r="6" fill="' + c.accent + '"/><circle cx="46" cy="20" r="6" fill="' + c.accent + '"/>';
    } else if (c.ears === 'cat') {
      ears = '<path d="M16 24 13 11l10 6M48 24l3-13-10 6" fill="' + c.accent + '"/>';
    } else if (c.ears === 'bunny') {
      ears = '<ellipse cx="22" cy="11" rx="4.5" ry="8" fill="' + c.accent + '" transform="rotate(-14 22 11)"/><ellipse cx="42" cy="11" rx="4.5" ry="8" fill="' + c.accent + '" transform="rotate(14 42 11)"/>';
    } else if (c.ears === 'sprout') {
      ears = '<path d="M32 16c0-5-3-8-8-9 1 5 4 8 8 9Zm0 0c0-5 3-8 8-9-1 5-4 8-8 9Z" fill="' + c.accent + '"/>';
    } else if (c.ears === 'antenna') {
      ears = '<path d="M22 18c-1-5 1-9 4-11M42 18c1-5-1-9-4-11" fill="' + c.accent + '"/><circle cx="26" cy="7" r="4" fill="' + c.accent + '"/><circle cx="38" cy="7" r="4" fill="' + c.accent + '"/>';
    } else if (c.ears === 'tuft') {
      ears = '<path d="M26 14c1-5 4-8 6-9 0 4 2 6 4 7-3 2-7 3-10 2Z" fill="' + c.accent + '"/>';
    }
    return '<svg viewBox="0 0 64 64" class="' + (sizeClass || '') + '" aria-hidden="true">' + ears +
      '<ellipse cx="32" cy="37" rx="22" ry="20" fill="' + c.body + '"/>' +
      '<ellipse cx="32" cy="39" rx="15" ry="13" fill="' + c.belly + '"/>' +
      '<path d="M20 35c2 2.5 5 2.5 7 0M37 35c2 2.5 5 2.5 7 0" stroke="' + c.dark + '" stroke-width="2.2" stroke-linecap="round" fill="none"/>' +
      '<path d="M28 43c2.5 2 5.5 2 8 0" stroke="' + c.dark + '" stroke-width="2.2" stroke-linecap="round" fill="none"/></svg>';
  }

  function currentCharacter() {
    for (var i = 0; i < CHARACTERS.length; i++) {
      if (CHARACTERS[i].name === selectedCharacter) return CHARACTERS[i];
    }
    return CHARACTERS[6];
  }

  function renderCharacters() {
    if (!characterGrid) return;
    characterGrid.innerHTML = '';
    CHARACTERS.forEach(function (c) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'character-card' + (c.name === selectedCharacter ? ' selected' : '');
      btn.setAttribute('aria-pressed', c.name === selectedCharacter ? 'true' : 'false');
      btn.innerHTML = '<span class="character-blob">' + blobSVG(c, 'character-blob') + '</span><span>' + c.name + '</span>';
      btn.addEventListener('click', function () {
        selectedCharacter = c.name;
        renderCharacters();
        updateAgentPreview();
      });
      characterGrid.appendChild(btn);
    });
  }

  function renderColors() {
    if (!colorRow) return;
    colorRow.innerHTML = '';
    PROFILE_COLORS.forEach(function (col) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'color-choice' + (col.name === selectedColor ? ' selected' : '');
      btn.setAttribute('aria-pressed', col.name === selectedColor ? 'true' : 'false');
      btn.innerHTML = '<span class="color-dot" style="background:' + col.hex + '"></span><span>' + col.name + '</span>';
      btn.addEventListener('click', function () {
        selectedColor = col.name;
        renderColors();
        updateAgentPreview();
      });
      colorRow.appendChild(btn);
    });
  }

  function updateAgentReady() {
    if (!agentCreateBtn) return;
    var ok = agentNameInput && agentNameInput.value.trim() &&
      agentJobInput && agentJobInput.value.trim();
    agentCreateBtn.classList.toggle('ready', !!ok);
  }

  function updateAgentPreview() {
    var c = currentCharacter();
    if (agentPreviewSvg) {
      agentPreviewSvg.outerHTML = blobSVG(c, 'agent-preview-svg').replace('<svg', '<svg id="agentPreviewSvg"');
      agentPreviewSvg = document.getElementById('agentPreviewSvg');
    }
    if (agentPreviewRing) {
      var col = PROFILE_COLORS.filter(function (x) { return x.name === selectedColor; })[0];
      agentPreviewRing.style.background = col ? (col.hex + '22') : '#dff5ef';
      agentPreviewRing.style.borderColor = c.body;
    }
    if (agentPreviewName) {
      var n = agentNameInput ? agentNameInput.value.trim() : '';
      agentPreviewName.textContent = n || 'Your agent';
    }
    if (agentPreviewSub) {
      var j = agentJobInput ? agentJobInput.value.trim() : '';
      agentPreviewSub.textContent = j || 'Choose a primary job';
    }
    updateAgentReady();
  }

  function openAgentView() {
    if (!channelView || !agentView) return;
    channelView.hidden = true;
    if (brainView) brainView.hidden = true;
    if (calViewEl) calViewEl.hidden = true;
    agentView.hidden = false;
    if (agentScroll) agentScroll.scrollTop = 0;
    renderCharacters();
    renderColors();
    updateAgentPreview();
    if (agentNameInput) agentNameInput.focus();
  }

  function closeAgentView() {
    if (!channelView || !agentView) return;
    agentView.hidden = true;
    channelView.hidden = false;
  }

  if (agentCancelBtn) agentCancelBtn.addEventListener('click', closeAgentView);

  var agentsBtn = document.getElementById('agentsBtn');
  if (agentsBtn) {
    agentsBtn.addEventListener('click', function () {
      openYourAgentsModal();
    });
  }

  [agentNameInput, agentJobInput].forEach(function (el) {
    if (!el) return;
    el.addEventListener('input', function () {
      el.classList.remove('error');
      updateAgentPreview();
    });
  });

  if (agentCreateBtn) {
    agentCreateBtn.addEventListener('click', function () {
      var name = agentNameInput ? agentNameInput.value.trim() : '';
      var job = agentJobInput ? agentJobInput.value.trim() : '';
      if (!name) {
        if (agentNameInput) { agentNameInput.classList.add('error'); agentNameInput.focus(); }
        showToast('Give your agent a name to continue');
        if (agentScroll) agentScroll.scrollTop = 0;
        return;
      }
      if (!job) {
        if (agentJobInput) { agentJobInput.classList.add('error'); agentJobInput.focus(); }
        showToast('Choose a primary job to continue');
        return;
      }
      var modeEl = agentForm ? agentForm.querySelector('input[name="agentMode"]:checked') : null;
      var mode = modeEl ? modeEl.value : 'Manual';
      var pinned = agentPinInput && agentPinInput.checked ? ' · pinned in sidebar' : '';
      closeAgentView();
      showToast('Agent “' + name + '” (' + selectedCharacter + ' · ' + job + ' · ' + mode + pinned + ') created');
      if (agentForm) agentForm.reset();
      if (agentPinInput) agentPinInput.checked = true;
      selectedCharacter = 'Theo';
      selectedColor = 'Charcoal';
      updateAgentPreview();
    });
  }
  if (agentForm) {
    agentForm.addEventListener('submit', function (e) {
      e.preventDefault();
      if (agentCreateBtn) agentCreateBtn.click();
    });
  }

  renderCharacters();
  renderColors();
  updateAgentPreview();

  // ---- Brain view ----
  var brainView = document.getElementById('brainView');
  var brainBody = document.getElementById('brainBody');
  var brainCanvas = document.getElementById('brainCanvas');
  var brainGraph = document.getElementById('brainGraph');
  var brainSearch = document.getElementById('brainSearch');
  var brainRightTitle = document.getElementById('brainRightTitle');

  var brainPan = { x: 0, y: 0, scale: 1 };
  var brainDrag = null;

  function applyBrainTransform() {
    if (!brainGraph) return;
    brainGraph.style.transform =
      'translate(' + brainPan.x + 'px,' + brainPan.y + 'px) scale(' + brainPan.scale + ')';
  }

  function openBrainView() {
    if (!channelView || !agentView || !brainView) return;
    channelView.hidden = true;
    agentView.hidden = true;
    if (calViewEl) calViewEl.hidden = true;
    brainView.hidden = false;
    brainPan = { x: 0, y: 0, scale: 1 };
    applyBrainTransform();
    clearBrainSelection();
  }

  function closeBrainView() {
    if (!brainView) return;
    brainView.hidden = true;
    if (channelView) channelView.hidden = false;
  }

  var brainBtnEl = document.getElementById('brainBtn');
  if (brainBtnEl) {
    brainBtnEl.addEventListener('click', function () {
      openBrainView();
    });
  }

  var brainBackBtn = document.getElementById('brainBack');
  if (brainBackBtn) brainBackBtn.addEventListener('click', closeBrainView);

  var brainPanelToggle = document.getElementById('brainPanelToggle');
  if (brainPanelToggle && brainBody) {
    brainPanelToggle.addEventListener('click', function () {
      brainBody.classList.toggle('left-hidden');
    });
  }

  var brainFiltersEl = document.getElementById('brainFilters');
  if (brainFiltersEl) {
    brainFiltersEl.addEventListener('click', function (e) {
      var btn = e.target.closest('.brain-filter');
      if (!btn) return;
      brainFiltersEl.querySelectorAll('.brain-filter').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      applyBrainFilter(btn.dataset.filter);
    });
  }

  function applyBrainFilter(kind) {
    if (!brainGraph) return;
    brainGraph.querySelectorAll('.brain-node').forEach(function (n) {
      var show = kind === 'All' || n.dataset.kind === kind ||
        (kind === 'Agent' && n.dataset.kind === 'Person');
      n.style.display = show ? '' : 'none';
    });
  }

  function clearBrainSelection() {
    if (!brainGraph) return;
    brainGraph.querySelectorAll('.brain-node').forEach(function (n) {
      n.classList.remove('selected', 'dim');
    });
    if (brainRightTitle) brainRightTitle.textContent = 'All things';
  }

  if (brainGraph) {
    brainGraph.addEventListener('click', function (e) {
      var node = e.target.closest('.brain-node');
      if (!node) return;
      brainGraph.querySelectorAll('.brain-node').forEach(function (n) {
        n.classList.toggle('selected', n === node);
        n.classList.toggle('dim', n !== node);
      });
      if (brainRightTitle) brainRightTitle.textContent = node.dataset.name || 'All things';
      if (brainSearch) brainSearch.value = node.dataset.name || '';
      showToast('Selected “' + (node.dataset.name || 'node') + '” in Brain');
    });
  }

  document.querySelectorAll('.brain-tree-row').forEach(function (row) {
    row.addEventListener('click', function () {
      var kind = row.dataset.tree === 'projects' ? 'Kind' : 'Person';
      if (brainFiltersEl) {
        brainFiltersEl.querySelectorAll('.brain-filter').forEach(function (b) {
          b.classList.toggle('active', b.dataset.filter === 'All');
        });
      }
      applyBrainFilter('All');
      showToast(row.textContent.trim().replace(/\s+/g, ' '));
      void kind;
    });
  });

  ['brainAllPages', 'brainRecent'].forEach(function (id) {
    var el = document.getElementById(id);
    if (el) {
      el.addEventListener('click', function () {
        showToast(el.textContent.trim() + ' — coming soon in Brain');
      });
    }
  });

  document.querySelectorAll('.by-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.by-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
    });
  });

  var brainZoomIn = document.getElementById('brainZoomIn');
  var brainZoomOut = document.getElementById('brainZoomOut');
  var brainZoomFit = document.getElementById('brainZoomFit');
  if (brainZoomIn) {
    brainZoomIn.addEventListener('click', function () {
      brainPan.scale = Math.min(2.5, brainPan.scale * 1.2);
      applyBrainTransform();
    });
  }
  if (brainZoomOut) {
    brainZoomOut.addEventListener('click', function () {
      brainPan.scale = Math.max(0.35, brainPan.scale / 1.2);
      applyBrainTransform();
    });
  }
  if (brainZoomFit) {
    brainZoomFit.addEventListener('click', function () {
      brainPan = { x: 0, y: 0, scale: 1 };
      applyBrainTransform();
      clearBrainSelection();
    });
  }

  if (brainCanvas) {
    brainCanvas.addEventListener('pointerdown', function (e) {
      if (e.target.closest('.brain-node')) return;
      brainDrag = { x: e.clientX, y: e.clientY, panX: brainPan.x, panY: brainPan.y };
      brainCanvas.classList.add('dragging');
      brainCanvas.setPointerCapture(e.pointerId);
    });
    brainCanvas.addEventListener('pointermove', function (e) {
      if (!brainDrag) return;
      brainPan.x = brainDrag.panX + (e.clientX - brainDrag.x);
      brainPan.y = brainDrag.panY + (e.clientY - brainDrag.y);
      applyBrainTransform();
    });
    function endBrainDrag() {
      brainDrag = null;
      brainCanvas.classList.remove('dragging');
    }
    brainCanvas.addEventListener('pointerup', endBrainDrag);
    brainCanvas.addEventListener('pointercancel', endBrainDrag);
    brainCanvas.addEventListener('wheel', function (e) {
      e.preventDefault();
      var factor = e.deltaY < 0 ? 1.1 : 0.9;
      brainPan.scale = Math.max(0.35, Math.min(2.5, brainPan.scale * factor));
      applyBrainTransform();
    }, { passive: false });
    brainCanvas.addEventListener('dblclick', function () {
      brainPan.scale = Math.min(2.5, brainPan.scale * 1.4);
      applyBrainTransform();
    });
  }

  if (brainSearch) {
    brainSearch.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        var q = brainSearch.value.trim().toLowerCase();
        if (!q) return;
        var hit = null;
        if (brainGraph) {
          brainGraph.querySelectorAll('.brain-node').forEach(function (n) {
            if (!hit && (n.dataset.name || '').toLowerCase().indexOf(q) !== -1) hit = n;
          });
        }
        if (hit) hit.click();
        else showToast('No node matching “' + brainSearch.value.trim() + '”');
      }
    });
  }

  // ---- Calendar view ----
  var calViewEl = document.getElementById('calView');
  var calTitleEl = document.getElementById('calTitle');
  var calMiniTitleEl = document.getElementById('calMiniTitle');
  var calMiniGridEl = document.getElementById('calMiniGrid');
  var calMonthViewEl = document.getElementById('calMonthView');
  var calDayViewEl = document.getElementById('calDayView');
  var calDayToolbarEl = document.getElementById('calDayToolbar');
  var calBodyEl = document.getElementById('calBody');
  var calNowPillEl = document.getElementById('calNowPill');
  var calNowLineEl = document.getElementById('calNowLine');
  var calTodayBtnEl = document.getElementById('calTodayBtn');

  var WORK_STATUSES = [
    { name: 'Done', color: '#22c58a' },
    { name: 'Running', color: '#15181d' },
    { name: 'Planned', color: '#7fb0e8' },
    { name: 'Failed', color: '#e86a6a' },
    { name: "Didn't run", color: '#f0a832' },
    { name: 'Paused', color: '#c3cad4' }
  ];
  // Seeded empty: live.js renders the real calendar filters from workspace
  // agents (renderCalendarAgentsLive). No invented agents here.
  var CAL_AGENTS = [];

  var calMode = 'Day';
  var calCursor = new Date();
  calCursor.setHours(0, 0, 0, 0);
  var calMonthCursor = new Date(calCursor.getFullYear(), calCursor.getMonth(), 1);

  function renderCalLeftFilters() {
    var workWrap = document.getElementById('calWorkFilters');
    if (workWrap && !workWrap.children.length) {
      WORK_STATUSES.forEach(function (s) {
        var label = document.createElement('label');
        label.className = 'cal-check-row';
        label.innerHTML =
          '<input type="checkbox" checked />' +
          '<span class="cal-check-box" style="background:' + s.color + ';border-color:' + s.color + '"></span>' +
          '<span>' + s.name + '</span>';
        label.querySelector('input').addEventListener('change', function () {
          showToast(s.name + ' filter ' + (this.checked ? 'on' : 'off'));
        });
        workWrap.appendChild(label);
      });
    }
    var agentWrap = document.getElementById('calAgentFilters');
    if (agentWrap && !agentWrap.children.length) {
      CAL_AGENTS.forEach(function (a) {
        var c = { name: a.name, body: a.body, belly: a.body, dark: '#232833', accent: a.accent, ears: a.ears };
        var label = document.createElement('label');
        label.className = 'cal-check-row';
        label.innerHTML =
          '<input type="checkbox" checked />' +
          '<span class="cal-check-box"></span>' +
          '<span class="cal-agent-mini">' + blobSVG(c, 'cal-agent-mini') + '</span>' +
          '<span>' + a.name + '</span>';
        label.querySelector('input').addEventListener('change', function () {
          showToast(a.name + ' filter ' + (this.checked ? 'on' : 'off'));
        });
        agentWrap.appendChild(label);
      });
    }
  }

  function sameCalDay(a, b) {
    return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  }

  function fmtCalTitle(d) {
    var days = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
    var months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
    return days[d.getDay()] + ', ' + months[d.getMonth()] + ' ' + d.getDate() + '  ' + d.getFullYear();
  }

  function renderCalMini() {
    if (!calMiniGridEl || !calMiniTitleEl) return;
    var months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
    calMiniTitleEl.textContent = months[calMonthCursor.getMonth()] + ' ' + calMonthCursor.getFullYear();
    var first = new Date(calMonthCursor.getFullYear(), calMonthCursor.getMonth(), 1);
    var startOffset = (first.getDay() + 6) % 7;
    var start = new Date(first);
    start.setDate(first.getDate() - startOffset);
    var today = new Date();
    today.setHours(0, 0, 0, 0);
    var html = '<span class="cal-mini-dow">Mo</span><span class="cal-mini-dow">Tu</span><span class="cal-mini-dow">We</span><span class="cal-mini-dow">Th</span><span class="cal-mini-dow">Fr</span><span class="cal-mini-dow">Sa</span><span class="cal-mini-dow">Su</span>';
    for (var i = 0; i < 42; i++) {
      var d = new Date(start);
      d.setDate(start.getDate() + i);
      var cls = 'cal-mini-day';
      if (d.getMonth() !== calMonthCursor.getMonth()) cls += ' other';
      if (sameCalDay(d, today)) cls += ' today';
      if (sameCalDay(d, calCursor)) cls += ' selected';
      html += '<button type="button" class="' + cls + '" data-y="' + d.getFullYear() + '" data-m="' + d.getMonth() + '" data-d="' + d.getDate() + '">' + d.getDate() + '</button>';
    }
    calMiniGridEl.innerHTML = html;
    if (calTodayBtnEl) calTodayBtnEl.disabled = sameCalDay(calCursor, today);
  }

  function renderCalMonth() {
    if (!calMonthViewEl) return;
    var first = new Date(calCursor.getFullYear(), calCursor.getMonth(), 1);
    var startOffset = (first.getDay() + 6) % 7;
    var start = new Date(first);
    start.setDate(first.getDate() - startOffset);
    var today = new Date();
    today.setHours(0, 0, 0, 0);
    var dows = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    var html = '<div class="cal-month-grid">';
    dows.forEach(function (d) { html += '<div class="cal-month-dow">' + d + '</div>'; });
    for (var i = 0; i < 42; i++) {
      var d = new Date(start);
      d.setDate(start.getDate() + i);
      var cls = 'cal-month-cell';
      if (d.getMonth() !== calCursor.getMonth()) cls += ' other';
      if (sameCalDay(d, today)) cls += ' today';
      if (sameCalDay(d, calCursor)) cls += ' selected';
      html += '<button type="button" class="' + cls + '" data-y="' + d.getFullYear() + '" data-m="' + d.getMonth() + '" data-d="' + d.getDate() + '"><span class="d-num">' + d.getDate() + '</span></button>';
    }
    html += '</div>';
    calMonthViewEl.innerHTML = html;
  }

  function updateCalNow() {
    if (!calViewEl || calViewEl.hidden) return;
    var now = new Date();
    var h = now.getHours();
    var m = now.getMinutes();
    var ap = h >= 12 ? 'PM' : 'AM';
    var h12 = h % 12 || 12;
    if (calNowPillEl) {
      calNowPillEl.textContent = 'Now · ' + h12 + ':' + (m < 10 ? '0' : '') + m + ' ' + ap;
    }
    if (calNowLineEl && calDayViewEl) {
      var rect = calDayViewEl.getBoundingClientRect();
      var pct = (h + m / 60) / 24;
      calNowLineEl.style.left = (30 + pct * Math.max(0, rect.width - 140)) + 'px';
      calNowLineEl.style.display = sameCalDay(calCursor, now) ? '' : 'none';
    }
  }

  function renderCalendar() {
    if (calTitleEl) {
      calTitleEl.textContent = calMode === 'Month'
        ? (['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'][calCursor.getMonth()] + ' ' + calCursor.getFullYear())
        : fmtCalTitle(calCursor);
    }
    if (calDayViewEl) calDayViewEl.hidden = calMode !== 'Day';
    if (calMonthViewEl) calMonthViewEl.hidden = calMode !== 'Month';
    if (calDayToolbarEl) calDayToolbarEl.style.display = calMode === 'Day' ? '' : 'none';
    if (calMode === 'Month') renderCalMonth();
    renderCalMini();
    updateCalNow();
  }

  function setCalCursor(y, m, d) {
    calCursor = new Date(y, m, d);
    calMonthCursor = new Date(y, m, 1);
    renderCalendar();
  }

  function openCalendarView() {
    if (!channelView || !agentView || !brainView || !calViewEl) return;
    channelView.hidden = true;
    agentView.hidden = true;
    brainView.hidden = true;
    calViewEl.hidden = false;
    renderCalLeftFilters();
    renderCalendar();
  }

  function closeCalendarView() {
    if (!calViewEl) return;
    calViewEl.hidden = true;
    if (channelView) channelView.hidden = false;
  }

  var calendarBtnEl = document.getElementById('calendarBtn');
  if (calendarBtnEl) calendarBtnEl.addEventListener('click', openCalendarView);

  var calCloseBtn = document.getElementById('calCloseBtn');
  if (calCloseBtn) calCloseBtn.addEventListener('click', closeCalendarView);
  var calBackBtn = document.getElementById('calBack');
  if (calBackBtn) calBackBtn.addEventListener('click', closeCalendarView);

  var calPanelToggleBtn = document.getElementById('calPanelToggle');
  if (calPanelToggleBtn && calBodyEl) {
    calPanelToggleBtn.addEventListener('click', function () {
      calBodyEl.classList.toggle('left-hidden');
    });
  }

  var calPrevBtn = document.getElementById('calPrev');
  var calNextBtn = document.getElementById('calNext');
  if (calPrevBtn) {
    calPrevBtn.addEventListener('click', function () {
      if (calMode === 'Month') setCalCursor(calCursor.getFullYear(), calCursor.getMonth() - 1, calCursor.getDate());
      else { var d = new Date(calCursor); d.setDate(d.getDate() - 1); setCalCursor(d.getFullYear(), d.getMonth(), d.getDate()); }
    });
  }
  if (calNextBtn) {
    calNextBtn.addEventListener('click', function () {
      if (calMode === 'Month') setCalCursor(calCursor.getFullYear(), calCursor.getMonth() + 1, calCursor.getDate());
      else { var d = new Date(calCursor); d.setDate(d.getDate() + 1); setCalCursor(d.getFullYear(), d.getMonth(), d.getDate()); }
    });
  }

  document.querySelectorAll('.cal-view-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.cal-view-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      calMode = btn.dataset.view;
      renderCalendar();
    });
  });

  document.querySelectorAll('.cal-range-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.cal-range-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      showToast(btn.dataset.range + ' view');
    });
  });

  if (calMiniGridEl) {
    calMiniGridEl.addEventListener('click', function (e) {
      var day = e.target.closest('.cal-mini-day');
      if (!day) return;
      setCalCursor(+day.dataset.y, +day.dataset.m, +day.dataset.d);
    });
  }
  if (calMonthViewEl) {
    calMonthViewEl.addEventListener('click', function (e) {
      var cell = e.target.closest('.cal-month-cell');
      if (!cell) return;
      setCalCursor(+cell.dataset.y, +cell.dataset.m, +cell.dataset.d);
      calMode = 'Day';
      document.querySelectorAll('.cal-view-btn').forEach(function (b) {
        b.classList.toggle('active', b.dataset.view === 'Day');
      });
      renderCalendar();
    });
  }

  var calMiniPrev = document.getElementById('calMiniPrev');
  var calMiniNext = document.getElementById('calMiniNext');
  if (calMiniPrev) {
    calMiniPrev.addEventListener('click', function () {
      calMonthCursor = new Date(calMonthCursor.getFullYear(), calMonthCursor.getMonth() - 1, 1);
      renderCalMini();
    });
  }
  if (calMiniNext) {
    calMiniNext.addEventListener('click', function () {
      calMonthCursor = new Date(calMonthCursor.getFullYear(), calMonthCursor.getMonth() + 1, 1);
      renderCalMini();
    });
  }

  if (calTodayBtnEl) {
    calTodayBtnEl.addEventListener('click', function () {
      var t = new Date();
      setCalCursor(t.getFullYear(), t.getMonth(), t.getDate());
    });
  }

  var calCreateBtnEl = document.getElementById('calCreateBtn');
  if (calCreateBtnEl) {
    calCreateBtnEl.addEventListener('click', function () {
      showToast('Create — add agent work or a meeting');
    });
  }
  var calSearchBtn = document.getElementById('calSearchBtn');
  if (calSearchBtn) {
    calSearchBtn.addEventListener('click', function () {
      if (typeof window.__openGlobalSearch === 'function') { window.__openGlobalSearch(); return; }
      showToast('Search — available when connected to the backend');
    });
  }
  var calTzSelect = document.getElementById('calTzSelect');
  if (calTzSelect) {
    calTzSelect.addEventListener('click', function () {
      showToast('Timezone — India (coming soon)');
    });
  }

  setInterval(updateCalNow, 30000);
  renderCalLeftFilters();
  renderCalendar();

  document.querySelectorAll('.plus-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var card = btn.closest('.action-card');
      var title = card ? card.querySelector('.card-title').textContent : 'Action';
      showToast(title + ' — coming soon in AgentCrew');
    });
  });

  // ============ BOARDS ============
  var boardEditor = document.getElementById('boardEditor');
  var boardCanvas = document.getElementById('boardCanvas');
  var boardEditorName = document.getElementById('boardEditorName');
  var boardsGrid = document.getElementById('boardsGrid');
  var boardsCount = document.getElementById('boardsCount');
  var templatesToggle = document.getElementById('templatesToggle');
  var templatesBox = templatesToggle ? templatesToggle.closest('.templates-box') : null;

  var boardItems = [
    { name: 'Sales Data', kind: 'sheet', sub: 'Sheet · 21 rows × 7 columns', tint: 'tint-green' },
    { name: 'Blank canvas 2', kind: 'canvas', sub: 'Blank canvas', tint: 'tint-blue' },
    { name: 'Launch plan', kind: 'plan', sub: 'Project plan', tint: 'tint-purple' }
  ];
  var currentBoardIndex = -1;
  var boardToolActive = 'Select';

  function boardThumbSVG(kind) {
    if (kind === 'sheet') {
      return '<svg width="120" height="78" viewBox="0 0 120 78" fill="none" aria-hidden="true"><rect x="4" y="6" width="112" height="66" rx="5" fill="#fff" stroke="#cfd6e2" stroke-width="1.4"/><path d="M4 22h112M4 36h112M4 50h112M4 62h112M38 6v66M72 6v66" stroke="#d7dde9" stroke-width="1.1"/><rect x="4" y="6" width="112" height="16" fill="#e6f4ea"/><rect x="74" y="38" width="40" height="12" fill="#fef3c7"/></svg>';
    }
    if (kind === 'doc' || kind === 'notes') {
      return '<svg width="78" height="98" viewBox="0 0 78 98" fill="none" aria-hidden="true"><path d="M16 6h32l12 13v73H16Z" fill="#fff" stroke="#cfd6e2" stroke-width="1.4"/><path d="M48 6v13h12" fill="#eef1f6" stroke="#cfd6e2" stroke-width="1.4"/><rect x="24" y="30" width="30" height="4" rx="2" fill="#c6cedd"/><rect x="24" y="42" width="30" height="4" rx="2" fill="#d7dde9"/><rect x="24" y="54" width="30" height="4" rx="2" fill="#d7dde9"/><rect x="24" y="66" width="20" height="4" rx="2" fill="#b7e4c7"/></svg>';
    }
    if (kind === 'flow' || kind === 'schema' || kind === 'brainstorm') {
      return '<svg width="110" height="80" viewBox="0 0 110 80" fill="none" aria-hidden="true"><ellipse cx="26" cy="18" rx="13" ry="8" fill="#d9f99d" stroke="#a3b18a"/><rect x="44" y="10" width="20" height="16" rx="3" fill="#fff" stroke="#cfd6e2" stroke-width="1.4"/><path d="M72 18l12 8-12 8-12-8Z" fill="#fde68a" stroke="#d4a017"/><ellipse cx="26" cy="62" rx="13" ry="8" fill="#d9f99d" stroke="#a3b18a"/><rect x="44" y="54" width="20" height="16" rx="3" fill="#fbcfe8" stroke="#db2777"/><path d="M39 18h5M60 26v28M39 62h5" stroke="#9aa7bd" stroke-width="1.4"/></svg>';
    }
    if (kind === 'plan' || kind === 'retro') {
      return '<svg width="126" height="82" viewBox="0 0 126 82" fill="none" aria-hidden="true"><rect x="6" y="10" width="34" height="64" rx="5" fill="#dcfce7" stroke="#a3b18a"/><rect x="46" y="10" width="34" height="64" rx="5" fill="#fce7f3" stroke="#db2777"/><rect x="86" y="10" width="34" height="64" rx="5" fill="#dbeafe" stroke="#3b82f6"/><rect x="13" y="18" width="20" height="10" rx="3" fill="#fff" opacity=".8"/><rect x="53" y="18" width="20" height="10" rx="3" fill="#fff" opacity=".8"/><rect x="93" y="18" width="20" height="10" rx="3" fill="#fff" opacity=".8"/><rect x="13" y="34" width="20" height="10" rx="3" fill="#fff" opacity=".8"/><rect x="53" y="34" width="20" height="10" rx="3" fill="#fff" opacity=".8"/><rect x="93" y="34" width="20" height="10" rx="3" fill="#fff" opacity=".8"/></svg>';
    }
    if (kind === 'slides') {
      return '<svg width="118" height="80" viewBox="0 0 118 80" fill="none" aria-hidden="true"><rect x="8" y="8" width="102" height="54" rx="5" fill="#fff" stroke="#cfd6e2" stroke-width="1.4"/><rect x="16" y="16" width="40" height="26" fill="#ede9fe"/><circle cx="88" cy="26" r="7" fill="#c4b5fd"/><path d="M16 50h40M16 57h28" stroke="#c6cedd" stroke-width="2" stroke-linecap="round"/></svg>';
    }
    if (kind === 'wireframe') {
      return '<svg width="116" height="80" viewBox="0 0 116 80" fill="none" aria-hidden="true"><rect x="8" y="8" width="100" height="64" rx="5" fill="#fff" stroke="#cfd6e2" stroke-width="1.4"/><path d="M8 28h100M8 56h100M42 8v20M42 28v28M74 28v28" stroke="#d7dde9" stroke-width="1.2"/><path d="M16 18h18" stroke="#c6cedd" stroke-width="2" stroke-linecap="round"/></svg>';
    }
    return '<svg width="66" height="50" viewBox="0 0 66 50" fill="none" aria-hidden="true"><rect x="4" y="6" width="58" height="38" rx="4" fill="#fff" stroke="#cfd6e2" stroke-width="1.4"/><circle cx="13" cy="14" r="1.6" fill="#d9dee8"/><circle cx="22" cy="14" r="1.6" fill="#d9dee8"/><circle cx="31" cy="14" r="1.6" fill="#d9dee8"/><circle cx="40" cy="14" r="1.6" fill="#d9dee8"/><circle cx="13" cy="23" r="1.6" fill="#d9dee8"/><circle cx="22" cy="23" r="1.6" fill="#d9dee8"/><circle cx="31" cy="23" r="1.6" fill="#d9dee8"/><circle cx="40" cy="23" r="1.6" fill="#d9dee8"/><path d="M8 36c5-6 10 1 16-3s11 2 17-1" stroke="#e86a6a" stroke-width="2" stroke-linecap="round"/><rect x="44" y="30" width="10" height="8" rx="1.5" fill="#f4d35e"/></svg>';
  }

  function boardCanvasHTML(item) {
    var title = '<div class="board-canvas-title">' + item.name + '</div>';
    if (item.kind === 'sheet') {
      var rows = '';
      var data = [
        ['Date', 'Order ID', 'Product', 'Region', 'Units', 'Unit Price', 'Total'],
        ['2026-11-02', 'ORD-1001', 'Wireless Mo…', 'North', '12', '$49.00', '$588.00'],
        ['2026-11-03', 'ORD-1002', '…' , 'South', '7', '$129.00', '$903.00'],
        ['2026-11-04', 'ORD-1003', '27" Monitor', 'East', '3', '$329.00', '$987.00'],
        ['2026-11-05', 'ORD-1004', 'USB-C Hub', 'West', '18', '$79.00', '$1,422.00']
      ];
      data.forEach(function (row, ri) {
        rows += '<tr>' + row.map(function (c) {
          return ri === 0 ? '<th>' + c + '</th>' : '<td>' + c + '</td>';
        }).join('') + '</tr>';
      });
      return '<div class="board-canvas-inner">' + title + '<div class="board-mini-sheet"><table>' + rows + '</table></div><p style="font-size:12px;color:#8b93a2">21 rows × 7 columns</p></div>';
    }
    if (item.kind === 'doc' || item.kind === 'notes') {
      return '<div class="board-canvas-inner">' + title + '<div class="board-doc-box"><div class="board-doc-line title"></div><div class="board-doc-line"></div><div class="board-doc-line"></div><div class="board-doc-line short"></div><div class="board-doc-line"></div><div class="board-doc-line short"></div></div></div>';
    }
    if (item.kind === 'plan' || item.kind === 'retro') {
      return '<div class="board-canvas-inner">' + title + '<div class="board-kanban"><div class="board-kanban-col"><div class="board-kanban-col-head">TO DO</div><div class="board-kanban-card">Kickoff outline</div><div class="board-kanban-card">Research notes</div></div><div class="board-kanban-col"><div class="board-kanban-col-head">DOING</div><div class="board-kanban-card">Draft v1</div></div><div class="board-kanban-col"><div class="board-kanban-col-head">DONE</div><div class="board-kanban-card">Brief approved</div></div></div></div>';
    }
    if (item.kind === 'flow' || item.kind === 'schema' || item.kind === 'brainstorm') {
      return '<div class="board-canvas-inner">' + title + '<div class="board-node-card">Start</div><div class="board-node-card" style="margin-left:150px">Step 1 — Details</div><div class="board-node-card" style="margin-left:300px">Done ✓</div></div>';
    }
    return '<p class="board-canvas-hint">Ask an agent in the chat: it puts ERDs, sheets, docs and diagrams here.</p>';
  }

  function renderBoards() {
    if (!boardsGrid) return;
    boardsGrid.innerHTML = '';
    boardItems.forEach(function (item, idx) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'board-thumb' + (idx === currentBoardIndex ? ' selected' : '');
      btn.setAttribute('aria-label', 'Open board ' + item.name);
      btn.innerHTML =
        '<span class="board-thumb-preview ' + item.tint + '">' + boardThumbSVG(item.kind) +
        '<span class="board-thumb-name">' + item.kindLabel(item) + '</span></span>' +
        '<span class="board-thumb-meta"><span><span class="board-thumb-title">' + item.name + '</span>' +
        '<span class="board-thumb-sub" style="display:block">' + item.sub + '</span></span></span>';
      btn.addEventListener('click', function () { openBoardPanel(idx); });
      boardsGrid.appendChild(btn);
    });
    if (boardsCount) boardsCount.textContent = String(boardItems.length);
  }

  // helper for chip label
  boardItems.forEach(function (it) { it.kindLabel = function (i) { return i.kind === 'sheet' ? 'Sheet' : i.kind === 'plan' ? 'Project plan' : i.kind === 'doc' ? 'Document' : 'Blank canvas'; }; });

  function openBoardPanel(idx) {
    var item = boardItems[idx];
    if (!item || !boardEditor) return;
    currentBoardIndex = idx;
    if (boardEditorName) boardEditorName.textContent = item.name;
    if (boardCanvas) boardCanvas.innerHTML = boardCanvasHTML(item);
    boardEditor.hidden = false;
    boardEditor.classList.remove('board-expanded');
    if (channelView) channelView.classList.add('split');
    renderBoards();
    showToast('Opened “' + item.name + '”');
  }

  function closeBoardPanel() {
    if (boardEditor) { boardEditor.hidden = true; boardEditor.classList.remove('board-expanded'); }
    currentBoardIndex = -1;
    document.querySelectorAll('.template-card.selected').forEach(function (c) { c.classList.remove('selected'); });
    renderBoards();
  }

  function createBoardFromTemplate(card) {
    var name = card.getAttribute('data-template') || 'Board';
    var kind = card.getAttribute('data-kind') || 'canvas';
    var tints = ['tint-green', 'tint-blue', 'tint-purple'];
    var item = {
      name: name === 'Blank canvas' ? nextBlankName() : name,
      kind: kind,
      sub: name,
      tint: tints[boardItems.length % tints.length],
      kindLabel: function (i) { return i.sub; }
    };
    boardItems.push(item);
    openBoardPanel(boardItems.length - 1);
    document.querySelectorAll('.template-card.selected').forEach(function (c) { c.classList.remove('selected'); });
    card.classList.add('selected');
    showToast('Created board “' + item.name + '”');
  }

  function nextBlankName() {
    var n = 2;
    var exists = true;
    while (exists) {
      exists = boardItems.some(function (b) { return b.name === 'Blank canvas ' + n; });
      if (exists) n++;
    }
    return 'Blank canvas ' + n;
  }

  document.querySelectorAll('.template-card').forEach(function (card) {
    card.addEventListener('click', function () { createBoardFromTemplate(card); });
  });

  var newBoardBtn = document.getElementById('newBoardBtn');
  if (newBoardBtn) {
    newBoardBtn.addEventListener('click', function () {
      var first = document.querySelector('.template-card');
      if (first) createBoardFromTemplate(first);
    });
  }

  if (templatesToggle && templatesBox) {
    templatesToggle.addEventListener('click', function () {
      var collapsed = templatesBox.classList.toggle('collapsed');
      templatesToggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    });
  }

  var boardCloseBtn = document.getElementById('boardCloseBtn');
  if (boardCloseBtn) boardCloseBtn.addEventListener('click', closeBoardPanel);
  var boardBackBtn = document.getElementById('boardEditorBack');
  if (boardBackBtn) boardBackBtn.addEventListener('click', closeBoardPanel);

  var boardNameBtn = document.getElementById('boardEditorNameBtn');
  if (boardNameBtn) {
    boardNameBtn.addEventListener('click', function () {
      if (currentBoardIndex < 0) return;
      var item = boardItems[currentBoardIndex];
      var next = prompt('Rename board', item.name);
      if (next && next.trim()) {
        item.name = next.trim();
        if (boardEditorName) boardEditorName.textContent = item.name;
        renderBoards();
        showToast('Board renamed to “' + item.name + '”');
      }
    });
  }

  var boardShareBtn = document.getElementById('boardShareBtn');
  if (boardShareBtn) boardShareBtn.addEventListener('click', function () { showToast('Share — invite people to this board'); });
  var boardChatBtn = document.getElementById('boardChatBtn');
  if (boardChatBtn) boardChatBtn.addEventListener('click', function () { showToast('Board chat — ask an agent, it fills this board'); });
  var boardMenuBtn = document.getElementById('boardMenuBtn');
  if (boardMenuBtn) boardMenuBtn.addEventListener('click', function () { showToast('Board options — coming soon'); });
  var boardExpandBtn = document.getElementById('boardExpandBtn');
  if (boardExpandBtn) boardExpandBtn.addEventListener('click', function () {
    if (!boardEditor) return;
    var expanded = boardEditor.classList.toggle('board-expanded');
    showToast(expanded ? 'Board expanded — click again to return' : 'Board back to split view');
  });
  var boardHistoryBtn = document.getElementById('boardHistoryBtn');
  if (boardHistoryBtn) boardHistoryBtn.addEventListener('click', function () { showToast('Version history — coming soon'); });
  var boardZoomBtn = document.getElementById('boardZoomBtn');
  if (boardZoomBtn) boardZoomBtn.addEventListener('click', function () {
    var cur = parseInt(boardZoomBtn.textContent, 10) || 100;
    var next = cur >= 150 ? 50 : cur + 25;
    boardZoomBtn.childNodes[0].textContent = next + '%';
    if (boardCanvas) boardCanvas.style.backgroundSize = (22 * next / 100) + 'px ' + (22 * next / 100) + 'px';
  });
  var boardUndoBtn = document.getElementById('boardUndoBtn');
  if (boardUndoBtn) boardUndoBtn.addEventListener('click', function () { showToast('Undo — nothing to undo'); });
  var boardRedoBtn = document.getElementById('boardRedoBtn');
  if (boardRedoBtn) boardRedoBtn.addEventListener('click', function () { showToast('Redo — nothing to redo'); });

  document.querySelectorAll('.board-tool[data-tool]').forEach(function (tool) {
    tool.addEventListener('click', function () {
      document.querySelectorAll('.board-tool[data-tool]').forEach(function (t) { t.classList.remove('active'); });
      tool.classList.add('active');
      boardToolActive = tool.getAttribute('data-tool');
      showToast(boardToolActive + ' tool');
    });
  });

  renderBoards();

  // ============ COMPUTER PANEL ============
  var computerBtn = document.getElementById('computerBtn');
  var computerPanel = document.getElementById('computerPanel');
  var channelMainCol = null;
  if (channelView) {
    channelMainCol = document.createElement('div');
    channelMainCol.className = 'channel-main';
    while (channelView.firstChild) {
      if (channelView.firstChild === computerPanel) break;
      channelMainCol.appendChild(channelView.firstChild);
    }
    if (computerPanel && computerPanel.parentNode === channelView) {
      channelView.insertBefore(channelMainCol, computerPanel);
    } else {
      channelView.appendChild(channelMainCol);
    }
  }

  function openComputerPanel() {
    if (!channelView || !computerPanel) return;
    channelView.classList.add('split');
    computerPanel.hidden = false;
    if (computerBtn) computerBtn.setAttribute('aria-expanded', 'true');
  }
  function closeComputerPanel() {
    if (!channelView || !computerPanel) return;
    channelView.classList.remove('split');
    computerPanel.hidden = true;
    if (computerBtn) computerBtn.setAttribute('aria-expanded', 'false');
  }
  function toggleComputerPanel() {
    if (!computerPanel) return;
    if (computerPanel.hidden) openComputerPanel(); else closeComputerPanel();
  }

  if (computerBtn) computerBtn.addEventListener('click', toggleComputerPanel);
  var computerCloseBtn = document.getElementById('computerCloseBtn');
  if (computerCloseBtn) computerCloseBtn.addEventListener('click', closeComputerPanel);

  var computerAllowBtn = document.getElementById('computerAllowBtn');
  var computerAllowText = document.getElementById('computerAllowText');
  var computerScreenText = document.getElementById('computerScreenText');
  var computerAllowed = false;
  // No agent is bound to the computer panel until live.js picks the first
  // real workspace agent (window.__computerAgentName). Neutral copy until then.
  function computerAgentLabel() { return window.__computerAgentName || 'No agent'; }
  if (computerAllowBtn) {
    computerAllowBtn.addEventListener('click', function () {
      var who = computerAgentLabel();
      computerAllowed = !computerAllowed;
      computerAllowBtn.textContent = computerAllowed ? 'Allowed ✓' : 'Allow';
      computerAllowBtn.classList.toggle('on', computerAllowed);
      if (computerAllowText) {
        computerAllowText.textContent = computerAllowed
          ? who + ' can use your computer'
          : who + ' asks before using your computer';
      }
      if (computerScreenText) computerScreenText.hidden = !computerAllowed;
      showToast(computerAllowed ? who + ' can now use your computer' : who + ' will ask before using your computer');
    });
  }

  // The Allow button is owned by live.js (it starts/stops the real computer).
  // app.js keeps only the neutral label until an agent is bound.

  document.querySelectorAll('.computer-mode-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.computer-mode-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      var mode = btn.getAttribute('data-mode');
      var screen = document.getElementById('computerScreen');
      var activity = document.getElementById('computerActivity');
      var logins = document.getElementById('computerLogins');
      if (screen) screen.hidden = mode !== 'Screen';
      if (activity) activity.hidden = mode !== 'Activity';
      if (logins) logins.hidden = mode !== 'Logins';
    });
  });

  document.querySelectorAll('.computer-view-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.computer-view-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      var mode = btn.getAttribute('data-view');
      var watching = document.getElementById('computerWatching');
      if (watching) {
        watching.textContent = mode === 'Take control' ? 'You are controlling' : 'Watching';
        watching.classList.toggle('taking', mode === 'Take control');
      }
      showToast(mode === 'Take control' ? 'You are controlling the computer' : 'Watching ' + (window.__computerAgentName || 'the agent') + '’s computer');
    });
  });

  var computerExpandBtn = document.getElementById('computerExpandBtn');
  if (computerExpandBtn && computerPanel) {
    computerExpandBtn.addEventListener('click', function () {
      computerPanel.classList.toggle('expanded');
      showToast(computerPanel.classList.contains('expanded') ? 'Computer expanded' : 'Computer shrunk');
    });
  }

  var computerRefreshBtn = document.getElementById('computerRefreshBtn');
  if (computerRefreshBtn) {
    computerRefreshBtn.addEventListener('click', function () {
      showToast('Computer refreshed');
    });
  }

  // ============ CHANNEL FILES ============
  // Seeded empty: live.js renders real Company Brain documents here.
  var seedFiles = [];
  var channelFiles = seedFiles.slice();
  var filesGrid = document.getElementById('filesGrid');
  var filesEmpty = document.getElementById('filesEmpty');
  var filesCountEl = document.getElementById('filesCount');
  var filesFilters = { q: '', type: 'All types', where: 'Everywhere', who: 'Everyone', when: 'Any time', sort: 'Newest' };
  var filesView = 'grid';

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
  function fileKindLabel(kind) {
    return { sheet: 'Sheet', doc: 'Document', pdf: 'PDF', img: 'Image', zip: 'Archive', media: 'Media', code: 'Code' }[kind] || 'File';
  }
  function fmtFileSize(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  }
  function fileAgo(ts) {
    var day = 86400000;
    var diff = Date.now() - ts;
    if (diff < 60000) return 'Just now';
    if (diff < 3600000) return Math.floor(diff / 60000) + ' min ago';
    if (diff < day) return Math.floor(diff / 3600000) + ' h ago';
    if (diff < 7 * day) return Math.floor(diff / day) + ' d ago';
    var d = new Date(ts);
    var months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    var h = d.getHours(), ap = h >= 12 ? 'PM' : 'AM';
    h = h % 12 || 12;
    return months[d.getMonth()] + ' ' + d.getDate() + ', ' + h + ':' + (d.getMinutes() < 10 ? '0' : '') + d.getMinutes() + ' ' + ap;
  }

  function visibleFiles() {
    var list = channelFiles.filter(function (f) {
      if (filesFilters.q && f.name.toLowerCase().indexOf(filesFilters.q.toLowerCase()) === -1) return false;
      if (filesFilters.type !== 'All types' && fileKindLabel(f.kind) !== filesFilters.type) return false;
      if (filesFilters.who !== 'Everyone' && f.author !== filesFilters.who) return false;
      return true;
    });
    list.sort(function (a, b) {
      if (filesFilters.sort === 'Oldest') return a.ts - b.ts;
      if (filesFilters.sort === 'Name A–Z') return a.name.localeCompare(b.name);
      if (filesFilters.sort === 'Name Z–A') return b.name.localeCompare(a.name);
      return b.ts - a.ts;
    });
    return list;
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

  function renderFiles() {
    if (!filesGrid) return;
    var list = visibleFiles();
    filesGrid.innerHTML = '';
    filesGrid.classList.toggle('list', filesView === 'list');
    list.forEach(function (f) {
      var card = document.createElement('button');
      card.type = 'button';
      card.className = 'file-card' + (filesView === 'list' ? ' list' : '');
      card.setAttribute('aria-label', 'Open file ' + f.name);
      var info = document.createElement('div');
      info.className = 'file-info';
      var meta = document.createElement('div'); meta.className = 'file-meta';
      meta.textContent = f.author + ' · ' + f.when;
      var nm = document.createElement('div'); nm.className = 'file-name';
      nm.textContent = f.name;
      var sub = document.createElement('div'); sub.className = 'file-sub';
      sub.textContent = f.ext + ' · ' + f.size + ' ·';
      var where = document.createElement('div'); where.className = 'file-sub';
      where.textContent = f.where;
      info.appendChild(meta); info.appendChild(nm); info.appendChild(sub); info.appendChild(where);
      var thumb = document.createElement('div');
      thumb.className = 'file-thumb';
      thumb.innerHTML = fileThumbIcon(f.kind);
      card.appendChild(thumb);
      card.appendChild(info);
      card.addEventListener('click', function () { showToast('Opening “' + f.name + '”'); });
      filesGrid.appendChild(card);
    });
    if (filesEmpty) filesEmpty.hidden = list.length > 0;
    if (filesCountEl) filesCountEl.textContent = String(channelFiles.length);
  }

  var filesSearch = document.getElementById('filesSearch');
  if (filesSearch) filesSearch.addEventListener('input', function () { filesFilters.q = filesSearch.value.trim(); renderFiles(); });

  function bindFilesDropdown(btnId, menuId, labelId, options, key) {
    var btn = document.getElementById(btnId), menu = document.getElementById(menuId), label = document.getElementById(labelId);
    if (!btn || !menu || !label) return;
    options.forEach(function (opt, i) {
      var item = document.createElement('button');
      item.type = 'button';
      item.className = 'files-menu-item' + (i === 0 ? ' sel' : '');
      item.innerHTML = '<span></span><span class="tick">✓</span>';
      item.firstChild.textContent = opt;
      item.addEventListener('click', function () {
        filesFilters[key] = opt;
        label.textContent = opt;
        menu.querySelectorAll('.files-menu-item').forEach(function (it) { it.classList.remove('sel'); });
        item.classList.add('sel');
        menu.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
        renderFiles();
      });
      menu.appendChild(item);
    });
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      var willOpen = menu.hidden;
      document.querySelectorAll('.files-menu').forEach(function (m) { m.hidden = true; });
      document.querySelectorAll('.files-filter-btn').forEach(function (b) { b.setAttribute('aria-expanded', 'false'); });
      menu.hidden = !willOpen;
      btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });
  }
  bindFilesDropdown('filesTypeBtn', 'filesTypeMenu', 'filesTypeLabel', ['All types', 'Sheet', 'Document', 'PDF', 'Image', 'Archive', 'Media', 'Code', 'File'], 'type');
  bindFilesDropdown('filesWhereBtn', 'filesWhereMenu', 'filesWhereLabel', ['Everywhere', 'This channel'], 'where');
  bindFilesDropdown('filesWhoBtn', 'filesWhoMenu', 'filesWhoLabel', ['Everyone'], 'who');
  bindFilesDropdown('filesWhenBtn', 'filesWhenMenu', 'filesWhenLabel', ['Any time', 'Last 7 days'], 'when');
  bindFilesDropdown('filesSortBtn', 'filesSortMenu', 'filesSortLabel', ['Newest', 'Oldest', 'Name A–Z', 'Name Z–A'], 'sort');
  document.addEventListener('click', function (e) {
    if (!e.target.closest('.files-filter')) {
      document.querySelectorAll('.files-menu').forEach(function (m) { m.hidden = true; });
      document.querySelectorAll('.files-filter-btn').forEach(function (b) { b.setAttribute('aria-expanded', 'false'); });
    }
  });

  var filesUploadBtn = document.getElementById('filesUploadBtn');
  var filesInput = document.getElementById('filesInput');
  if (filesUploadBtn && filesInput) {
    filesUploadBtn.addEventListener('click', function () { filesInput.click(); });
    filesInput.addEventListener('change', function () {
      var added = 0;
      Array.prototype.forEach.call(filesInput.files, function (file) {
        var ext = (file.name.split('.').pop() || '').toUpperCase();
        channelFiles.unshift({
          name: file.name, ext: ext || 'FILE', size: fmtFileSize(file.size),
          author: 'You', when: fileAgo(Date.now()), where: 'Shared in the channel',
          kind: fileKindOf(file.name), ts: Date.now()
        });
        added++;
      });
      filesInput.value = '';
      if (added) { renderFiles(); showToast(added === 1 ? 'File uploaded to this channel' : added + ' files uploaded to this channel'); }
    });
  }

  var filesListBtn = document.getElementById('filesListViewBtn');
  var filesGridBtn = document.getElementById('filesGridViewBtn');
  if (filesListBtn) filesListBtn.addEventListener('click', function () {
    filesView = 'list';
    filesListBtn.classList.add('active');
    if (filesGridBtn) filesGridBtn.classList.remove('active');
    renderFiles();
  });
  if (filesGridBtn) filesGridBtn.addEventListener('click', function () {
    filesView = 'grid';
    filesGridBtn.classList.add('active');
    if (filesListBtn) filesListBtn.classList.remove('active');
    renderFiles();
  });

  renderFiles();

  // ============ PINNED MESSAGES ============
  // Seeded empty: live.js renders real pinned messages from the API.
  var pinnedMessages = [];
  var pinnedList = document.getElementById('pinnedList');
  var pinnedEmpty = document.getElementById('pinnedEmpty');

  function initialsOf(name) {
    return name.split(/\s+/).map(function (w) { return w[0]; }).join('').slice(0, 2).toUpperCase();
  }
  function renderPinned() {
    if (!pinnedList) return;
    pinnedList.innerHTML = '';
    pinnedMessages.forEach(function (m, idx) {
      var item = document.createElement('div');
      item.className = 'pinned-item';
      var av = document.createElement('div');
      av.className = 'pinned-avatar' + (m.agent ? ' agent' : '');
      av.textContent = initialsOf(m.author);
      var body = document.createElement('div');
      body.className = 'pinned-body';
      var author = document.createElement('div');
      author.className = 'pinned-author';
      author.textContent = m.author;
      if (m.time) {
        var t = document.createElement('span');
        t.textContent = m.time;
        author.appendChild(t);
      }
      var txt = document.createElement('div');
      txt.className = 'pinned-text';
      txt.textContent = m.text;
      var src = document.createElement('div');
      src.className = 'pinned-source';
      src.textContent = m.source || 'Pinned message';
      body.appendChild(author); body.appendChild(txt); body.appendChild(src);
      var unpin = document.createElement('button');
      unpin.type = 'button';
      unpin.className = 'pinned-unpin';
      unpin.textContent = 'Unpin';
      unpin.setAttribute('aria-label', 'Unpin message');
      unpin.addEventListener('click', function () {
        pinnedMessages.splice(idx, 1);
        renderPinned();
        showToast('Message unpinned');
      });
      item.appendChild(av); item.appendChild(body); item.appendChild(unpin);
      pinnedList.appendChild(item);
    });
    if (pinnedEmpty) pinnedEmpty.hidden = pinnedMessages.length > 0;
  }
  renderPinned();

  // ============ TASKS ============
  // Seeded empty: live.js renders real workspace tasks from the API.
  var channelTasks = [];
  var tasksList = document.getElementById('tasksList');
  var tasksEmpty = document.getElementById('tasksEmpty');
  var tasksRunning = document.getElementById('tasksRunning');

  var taskStatusMeta = {
    running: 'Running',
    planned: 'Planned',
    done: 'Done',
    failed: 'Failed',
    cancelled: 'Cancelled'
  };

  function renderTasks() {
    if (!tasksList) return;
    tasksList.innerHTML = '';
    var running = channelTasks.filter(function (t) { return t.status === 'running'; }).length;
    if (tasksRunning) {
      tasksRunning.hidden = running === 0;
      tasksRunning.innerHTML = '';
      if (running > 0) {
        tasksRunning.appendChild(document.createTextNode(''));
        var b = document.createElement('b');
        b.textContent = running === 1 ? '1 agent is working' : running + ' agents are working';
        tasksRunning.appendChild(b);
        tasksRunning.appendChild(document.createTextNode(' in this conversation.'));
      }
    }
    channelTasks.forEach(function (task) {
      var row = document.createElement('div');
      row.className = 'task-row' + (task.status === 'done' ? ' is-done' : '');

      var av = document.createElement('div');
      av.className = 'task-avatar';
      av.textContent = initialsOf(task.agent);

      var body = document.createElement('div');
      body.className = 'task-body';
      var title = document.createElement('div');
      title.className = 'task-title' + (task.status === 'done' ? ' done' : task.status === 'cancelled' ? ' cancelled' : '');
      title.textContent = task.title;
      var meta = document.createElement('div');
      meta.className = 'task-meta';
      meta.textContent = task.agent + (task.status === 'running' ? ' · ' + (task.started || 'Running') : task.status === 'done' ? ' · Done' : task.status === 'cancelled' ? ' · Cancelled' : ' · Planned');
      body.appendChild(title);
      body.appendChild(meta);

      var status = document.createElement('span');
      status.className = 'task-status ' + task.status;
      var dot = document.createElement('span');
      dot.className = 'dot';
      status.appendChild(dot);
      status.appendChild(document.createTextNode(taskStatusMeta[task.status]));

      row.appendChild(av);
      row.appendChild(body);
      row.appendChild(status);

      if (task.status === 'planned') {
        var startBtn = document.createElement('button');
        startBtn.type = 'button';
        startBtn.className = 'pinned-unpin';
        startBtn.textContent = 'Start';
        startBtn.addEventListener('click', function () {
          task.status = 'running';
          task.started = 'Started just now';
          renderTasks();
          showToast(task.agent + ' started “' + task.title + '”');
        });
        row.appendChild(startBtn);
      } else if (task.status === 'running') {
        var doneBtn = document.createElement('button');
        doneBtn.type = 'button';
        doneBtn.className = 'task-check';
        doneBtn.setAttribute('aria-label', 'Mark done');
        doneBtn.textContent = '✓';
        doneBtn.title = 'Mark done';
        doneBtn.addEventListener('click', function () {
          task.status = 'done';
          renderTasks();
          showToast('Task done — “' + task.title + '”');
        });
        row.appendChild(doneBtn);
        var cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'pinned-unpin';
        cancelBtn.textContent = 'Cancel';
        cancelBtn.addEventListener('click', function () {
          task.status = 'cancelled';
          renderTasks();
          showToast('Task cancelled');
        });
        row.appendChild(cancelBtn);
      }

      tasksList.appendChild(row);
    });
    if (tasksEmpty) tasksEmpty.hidden = channelTasks.length > 0;
  }
  renderTasks();

  var newTaskBtn = document.getElementById('newTaskBtn');
  var taskForm = document.getElementById('taskForm');
  var taskNameInput = document.getElementById('taskNameInput');
  var taskAgentSelect = document.getElementById('taskAgentSelect');
  var taskFormCancel = document.getElementById('taskFormCancel');
  if (newTaskBtn && taskForm) {
    newTaskBtn.addEventListener('click', function () {
      taskForm.hidden = !taskForm.hidden;
      if (!taskForm.hidden && taskNameInput) taskNameInput.focus();
    });
  }
  if (taskFormCancel && taskForm) {
    taskFormCancel.addEventListener('click', function () { taskForm.hidden = true; });
  }
  if (taskForm) {
    taskForm.addEventListener('submit', function (e) {
      e.preventDefault();
      var title = taskNameInput ? taskNameInput.value.trim() : '';
      if (!title) { showToast('Give the task a name first'); if (taskNameInput) taskNameInput.focus(); return; }
      channelTasks.unshift({ title: title, agent: taskAgentSelect ? taskAgentSelect.value : '', status: 'planned', started: '' });
      if (taskNameInput) taskNameInput.value = '';
      taskForm.hidden = true;
      renderTasks();
      showToast('Task added — “' + title + '”');
    });
  }

  document.querySelectorAll('.pinned-agent').forEach(function (btn) {
    btn.addEventListener('click', function () {
      if (btn.id === 'pinAgentBtn') return;
      var nameEl = btn.querySelector('.pinned-name');
      var name = nameEl ? nameEl.textContent : 'Agent';
      showToast('Opening agent “' + name + '”…');
    });
  });

  // Composer: auto-grow, enable send, send on Enter / button
  var input = document.getElementById('msgInput');
  var sendBtn = document.getElementById('sendBtn');
  var messages = document.getElementById('messages');
  var scroller = document.getElementById('panelScroll');

  function autoGrow() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 140) + 'px';
    sendBtn.classList.toggle('ready', input.value.trim().length > 0);
  }
  input.addEventListener('input', autoGrow);

  function nowTime() {
    var d = new Date(), h = d.getHours(), m = d.getMinutes();
    var ap = h >= 12 ? 'PM' : 'AM';
    h = h % 12 || 12;
    return h + ':' + (m < 10 ? '0' : '') + m + ' ' + ap;
  }

  function sendMessage() {
    var text = input.value.trim();
    if (!text) return;
    var row = document.createElement('div');
    row.className = 'msg-row';

    var avatar = document.createElement('div');
    avatar.className = 'user-avatar';
    avatar.textContent = 'Y';

    var wrap = document.createElement('div');
    var head = document.createElement('div');
    head.className = 'msg-head';
    var author = document.createElement('span');
    author.className = 'msg-author';
    author.textContent = 'You';
    var time = document.createElement('span');
    time.className = 'msg-time';
    time.textContent = nowTime();
    head.appendChild(author); head.appendChild(time);

    var body = document.createElement('div');
    body.className = 'msg-body';
    body.textContent = text;

    wrap.appendChild(head); wrap.appendChild(body);
    row.appendChild(avatar); row.appendChild(wrap);
    messages.appendChild(row);

    input.value = '';
    autoGrow();
    input.focus();
    scroller.scrollTop = scroller.scrollHeight;
  }

  sendBtn.addEventListener('click', sendMessage);
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  // Composer toolbar: @ / emoji / AA / voice are wired for real in live.js
  // (capture phase). This fallback only fires when live.js is offline, so it
  // never intercepts a working button.
  document.querySelectorAll('.tool-btn').forEach(function (btn) {
    if (btn === sendBtn) return;
    btn.addEventListener('click', function () {
      if (btn.dataset.liveHandled) return;
      var label = btn.getAttribute('aria-label') || 'Tool';
      showToast(label + ' — available when connected to the backend');
    });
  });

  autoGrow();
  // live.js draws agent avatars and creates agents; it reads the character
  // list from here and the current picker selection.
  window.AgentArenaCharacters = CHARACTERS;
  window.AgentArenaPicker = {
    character: function () { return selectedCharacter; },
    color: function () {
      var col = PROFILE_COLORS.filter(function (x) { return x.name === selectedColor; })[0];
      return col ? col.hex : '';
    }
  };
})();
