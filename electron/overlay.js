// ========================================================
// SINBHA DESKTOP OVERLAY CONTROLLER
// Handles 3D bird flight, cursor dragging, custom snooze minutes,
// reverse flight departures, and sequential task queueing.
// ========================================================

document.addEventListener("DOMContentLoaded", () => {
  const flightWrapper = document.getElementById("overlayFlightWrapper");
  const birdActor = document.getElementById("overlayBirdActor");
  const noteEl = document.getElementById("overlayNote");
  const noteTitle = document.getElementById("overlayNoteTitle");
  const noteDue = document.getElementById("overlayNoteDue");

  const quickChatPopup = document.getElementById("overlayQuickChatPopup");
  const qcMessages = document.getElementById("qcMessages");
  const qcInput = document.getElementById("qcInput");
  const qcSendBtn = document.getElementById("qcSendBtn");
  const qcOpenAppBtn = document.getElementById("qcOpenAppBtn");
  const qcCloseBtn = document.getElementById("qcCloseBtn");

  const actionPopup = document.getElementById("overlayActionPopup");
  const closePopupBtn = document.getElementById("overlayClosePopupBtn");
  const popupTitle = document.getElementById("overlayPopupTitle");
  const popupDue = document.getElementById("overlayPopupDue");
  const doneBtn = document.getElementById("overlayDoneBtn");
  const snoozeToggleBtn = document.getElementById("overlaySnoozeToggleBtn");
  const snoozeMenu = document.getElementById("overlaySnoozeMenu");
  const snoozeMinsInput = document.getElementById("overlaySnoozeMinsInput");
  const snoozeSubmitBtn = document.getElementById("overlaySnoozeSubmitBtn");
  const chatBtn = document.getElementById("overlayChatBtn");

  let currentTask = null;
  let currentReminderId = null;
  let flightTimer = null;
  let isMouseOverInteractive = false;
  let isFlyingReverse = false;

  // Alarm audio state (declared early to avoid TDZ before initial idle setup)
  let audioContext = null;
  let alarmInterval = null;
  let speechLoopTimeout = null;
  let alarmCurrentGain = 0.15;
  let isAlarmAudioPlaying = false;
  let customAudioEl = null;

  // Dragging & Left-edge Assistive-Ball perch state
  let leftTuckedX = -38;
  let videoTuckedX = -62;
  const LEFT_POPPED_X = 14;
  const FADE_AFTER_CLOSE_MS = 3200;
  let perchY = 110;
  let fadeTransparencyTimer = null;
  let isEdgeTucked = true;
  let isVideoPlaybackMode = false;
  let hasPendingQuickChatCard = false;
  let isSubmittingQuickChat = false;
  let lastQuickChatOpenAt = 0;

  let isDraggingBird = false;
  let hasDraggedBird = false;
  let mouseStartX = 0;
  let mouseStartY = 0;
  let birdStartX = 0;
  let birdStartY = 0;

  // Initial state: click-through everywhere
  if (window.electronAPI) {
    window.electronAPI.setIgnoreMouseEvents(true, { forward: true });
  }

  // Helper to safely update ignore mouse events
  function updateMouseIgnore() {
    if (!window.electronAPI) return;
    const quickChatOpen = quickChatPopup && quickChatPopup.style.display === "flex";
    if (isDraggingBird || isMouseOverInteractive || quickChatOpen) {
      window.electronAPI.setIgnoreMouseEvents(false);
    } else {
      window.electronAPI.setIgnoreMouseEvents(true, { forward: true });
    }
  }

  function clampPerchY(rawY) {
    const bottomGuard = isVideoPlaybackMode ? Math.max(220, Math.round((window.innerHeight || 768) * 0.26)) : 210;
    const maxY = Math.max(40, (window.innerHeight || 768) - bottomGuard);
    return Math.max(36, Math.min(maxY, rawY));
  }

  function clearTransparencyTimer() {
    if (fadeTransparencyTimer) {
      clearTimeout(fadeTransparencyTimer);
      fadeTransparencyTimer = null;
    }
  }

  function scheduleTransparencyTimerAfterClose() {
    clearTransparencyTimer();
    const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
    if (isQcOpen || currentTask || isDraggingBird || isFlyingReverse) return;
    fadeTransparencyTimer = setTimeout(() => {
      const stillClosed = !quickChatPopup || quickChatPopup.style.display !== "flex";
      if (stillClosed && !currentTask && !isDraggingBird && !isFlyingReverse && flightWrapper) {
        flightWrapper.classList.add("is-edge-tucked");
        flightWrapper.style.opacity = "";
      }
    }, FADE_AFTER_CLOSE_MS);
  }

  function getRestingEdgeX() {
    return isVideoPlaybackMode ? videoTuckedX : leftTuckedX;
  }

  function tuckToLeftEdge() {
    clearTransparencyTimer();
    if (document.body) document.body.classList.remove("quick-chat-active");
    if (quickChatPopup) quickChatPopup.style.display = "none";
    if (window.electronAPI && typeof window.electronAPI.setOverlayFocusable === "function") {
      window.electronAPI.setOverlayFocusable(false);
    }
    isEdgeTucked = true;
    const restX = getRestingEdgeX();
    perchY = clampPerchY(perchY);
    if (flightWrapper && !currentTask && !isFlyingReverse) {
      flightWrapper.classList.remove("is-flying", "is-landed", "is-flying-reverse", "is-edge-tucked");
      flightWrapper.classList.add("is-idle-perch");
      flightWrapper.style.display = "block";
      flightWrapper.style.transform = "none";
      flightWrapper.style.animation = "";
      flightWrapper.style.transition = "";
      flightWrapper.style.left = `${restX}px`;
      flightWrapper.style.top = `${perchY}px`;
      flightWrapper.style.opacity = "1";
    }
    const hovered = document.querySelectorAll(".interactive-area:hover");
    if (hovered.length === 0) {
      isMouseOverInteractive = false;
    }
    updateMouseIgnore();
    syncBirdHitbox();
    scheduleTransparencyTimerAfterClose();
  }

  function syncBirdHitbox(customX, customY) {
    if (!window.electronAPI || typeof window.electronAPI.reportBirdHitbox !== "function") return;
    const x = typeof customX === "number" ? customX : getRestingEdgeX();
    const y = typeof customY === "number" ? customY : perchY;
    const w = currentTask ? 250 : 136;
    const h = currentTask ? 290 : 196;
    window.electronAPI.reportBirdHitbox({ x, y, width: w, height: h });
  }

  function closeQuickChat() {
    hasPendingQuickChatCard = false;
    tuckToLeftEdge();
  }

  function openQuickChat() {
    if (!quickChatPopup) return;
    lastQuickChatOpenAt = Date.now();
    if (actionPopup) actionPopup.style.display = "none";
    // Immediately cancel any pending transparency timer and restore normal full opacity
    clearTransparencyTimer();
    isEdgeTucked = false;

    if (flightWrapper) {
      flightWrapper.classList.remove("is-edge-tucked");
      flightWrapper.classList.add("is-idle-perch");
      flightWrapper.style.left = `${LEFT_POPPED_X}px`;
      flightWrapper.style.top = `${perchY}px`;
      flightWrapper.style.transform = "none";
      flightWrapper.style.opacity = "1";
    }

    const left = LEFT_POPPED_X + 136 + 10;
    const maxTop = Math.max(16, (window.innerHeight || 768) - 430);
    const top = Math.max(16, Math.min(maxTop, perchY - 10));
    quickChatPopup.style.left = `${left}px`;
    quickChatPopup.style.top = `${top}px`;
    quickChatPopup.style.right = "auto";

    quickChatPopup.style.display = "flex";
    if (document.body) document.body.classList.add("quick-chat-active");
    isMouseOverInteractive = true;
    updateMouseIgnore();
    // NOTE: Quick Chat remains open indefinitely until user explicitly clicks X
    if (window.electronAPI && typeof window.electronAPI.setOverlayFocusable === "function") {
      window.electronAPI.setOverlayFocusable(true).then(() => {
        if (qcInput) setTimeout(() => qcInput.focus(), 40);
      });
    } else if (qcInput) {
      setTimeout(() => qcInput.focus(), 40);
    }
  }

  function enterIdlePerch() {
    stopAlarmAudioAndSpeech();
    if (flightTimer) clearTimeout(flightTimer);
    if (noteEl) noteEl.style.display = "none";
    if (actionPopup) actionPopup.style.display = "none";
    if (snoozeMenu) snoozeMenu.style.display = "none";
    currentTask = null;
    currentReminderId = null;
    isDraggingBird = false;
    hasDraggedBird = false;
    isFlyingReverse = false;
    tuckToLeftEdge();
  }

  // Start half-tucked quietly at left edge on desktop load
  enterIdlePerch();

  // Set up hover tracking for interactive elements
  const interactiveElements = document.querySelectorAll(".interactive-area");
  interactiveElements.forEach(el => {
    el.addEventListener("mouseenter", () => {
      isMouseOverInteractive = true;
      updateMouseIgnore();
    });
    el.addEventListener("mouseleave", () => {
      setTimeout(() => {
        if (!isDraggingBird) {
          const hovered = document.querySelectorAll(".interactive-area:hover");
          if (hovered.length === 0) {
            isMouseOverInteractive = false;
            updateMouseIgnore();
          }
        }
      }, 60);
    });
  });

  // Keep mouse hit-testing responsive across child nodes without relying on single-shot mouseenter
  document.addEventListener("mousemove", (e) => {
    if (isDraggingBird) return;
    const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
    if (isQcOpen) return;
    const overInteractive = Boolean(e.target && typeof e.target.closest === "function" && e.target.closest(".interactive-area"));
    if (overInteractive !== isMouseOverInteractive) {
      isMouseOverInteractive = overInteractive;
      updateMouseIgnore();
    }
  });
  function repositionPopup(birdX, birdY) {
    if (!actionPopup) return;
    const popupWidth = 320;
    const popupHeight = 180;
    let left = birdX - popupWidth - 14;
    // If overflowing left edge of screen, position to the right of bird
    if (left < 16) {
      left = birdX + 270 + 14;
    }
    // Clamp to viewport width
    if (left + popupWidth > window.innerWidth - 16) {
      left = window.innerWidth - popupWidth - 16;
    }
    if (left < 16) left = 16;

    // Clamp top
    const top = Math.max(16, Math.min(window.innerHeight - popupHeight - 20, birdY + 10));
    actionPopup.style.left = `${left}px`;
    actionPopup.style.top = `${top}px`;
    actionPopup.style.right = "auto";
    actionPopup.style.bottom = "auto";
  }

  // ========================================================
  // ALARM AUDIO & SPEECH ENGINE (Windows Desktop Companion)
  // Loops audio chime with rising volume, TextToSpeech voice,
  // custom song audio, and graceful fallbacks until dismissed.
  // ========================================================

  function stopAlarmAudioAndSpeech() {
    isAlarmAudioPlaying = false;
    if (alarmInterval) {
      clearInterval(alarmInterval);
      alarmInterval = null;
    }
    if (speechLoopTimeout) {
      clearTimeout(speechLoopTimeout);
      speechLoopTimeout = null;
    }
    if (window.speechSynthesis) {
      try { window.speechSynthesis.cancel(); } catch (e) {}
    }
    if (customAudioEl) {
      try {
        customAudioEl.pause();
        customAudioEl.currentTime = 0;
      } catch (e) {}
      customAudioEl = null;
    }
    alarmCurrentGain = 0.15;
  }

  function playAlarmChimeNote(freq, startTime, duration, gainVal) {
    try {
      if (!audioContext) {
        audioContext = new (window.AudioContext || window.webkitAudioContext)();
      }
      if (audioContext.state === 'suspended') {
        audioContext.resume();
      }

      const osc = audioContext.createOscillator();
      const gainNode = audioContext.createGain();

      osc.type = 'sine';
      osc.frequency.setValueAtTime(freq, startTime);

      gainNode.gain.setValueAtTime(0.001, startTime);
      gainNode.gain.exponentialRampToValueAtTime(gainVal, startTime + 0.05);
      gainNode.gain.exponentialRampToValueAtTime(0.0001, startTime + duration);

      osc.connect(gainNode);
      gainNode.connect(audioContext.destination);

      osc.start(startTime);
      osc.stop(startTime + duration + 0.1);
    } catch (e) {}
  }

  function startLoopingAlarmChime() {
    if (isAlarmAudioPlaying) return;
    isAlarmAudioPlaying = true;
    alarmCurrentGain = 0.15;

    const playChordPattern = () => {
      if (!isAlarmAudioPlaying) return;
      try {
        if (!audioContext) {
          audioContext = new (window.AudioContext || window.webkitAudioContext)();
        }
        const now = audioContext.currentTime;
        // Melodic triple chime (E5 -> G#5 -> B5)
        playAlarmChimeNote(659.25, now, 0.35, alarmCurrentGain);
        playAlarmChimeNote(830.61, now + 0.18, 0.35, alarmCurrentGain);
        playAlarmChimeNote(987.77, now + 0.36, 0.55, alarmCurrentGain);

        // Gradually rising volume ramp up to 0.75
        if (alarmCurrentGain < 0.75) {
          alarmCurrentGain = Math.min(0.75, alarmCurrentGain + 0.06);
        }
      } catch (e) {}
    };

    playChordPattern();
    alarmInterval = setInterval(playChordPattern, 2400);
  }

  function triggerAlarmExperience(task) {
    stopAlarmAudioAndSpeech();

    const mode = task.sound_mode || 'alarm_tone';
    const userName = task.user_name || 'Friend';
    const rawTitle = (task.title || 'your task').trim();
    const taskAction = rawTitle.toLowerCase().startsWith('to ') ? rawTitle.substring(3).trim() : rawTitle;
    const speechMessage = task.speech_text || `Hey ${userName}, it is time to ${taskAction}`;

    if (mode === 'song' && task.custom_song_uri) {
      try {
        customAudioEl = new Audio(task.custom_song_uri);
        customAudioEl.loop = true;
        customAudioEl.volume = 0.3;
        const playPromise = customAudioEl.play();
        if (playPromise !== undefined) {
          playPromise.then(() => {
            // Gradually ramp volume
            const songVolInterval = setInterval(() => {
              if (!customAudioEl || customAudioEl.paused) {
                clearInterval(songVolInterval);
                return;
              }
              if (customAudioEl.volume < 0.95) {
                customAudioEl.volume = Math.min(1.0, customAudioEl.volume + 0.1);
              } else {
                clearInterval(songVolInterval);
              }
            }, 2000);
          }).catch(() => {
            // Fallback to alarm tone on audio playback failure
            startLoopingAlarmChime();
          });
        }
        return;
      } catch (e) {
        startLoopingAlarmChime();
        return;
      }
    }

    if (mode === 'voice' || mode === 'voice_then_tone') {
      if ('speechSynthesis' in window) {
        try {
          const speakUtterance = () => {
            if (!currentTask) return;
            const utterance = new SpeechSynthesisUtterance(speechMessage);
            utterance.rate = 0.95;
            utterance.pitch = 1.05;

            utterance.onend = () => {
              if (mode === 'voice_then_tone') {
                startLoopingAlarmChime();
              } else if (mode === 'voice') {
                // Loop speech every 5 seconds until dismissed
                speechLoopTimeout = setTimeout(speakUtterance, 5000);
              }
            };

            utterance.onerror = () => {
              // Fallback to alarm tone if speech synthesis errors out
              startLoopingAlarmChime();
            };

            window.speechSynthesis.speak(utterance);
          };

          speakUtterance();
          return;
        } catch (e) {
          // Never crash if TTS is not installed or errors
          startLoopingAlarmChime();
          return;
        }
      } else {
        startLoopingAlarmChime();
        return;
      }
    }

    // Default: alarm_tone
    startLoopingAlarmChime();
  }

  // Show bird with forward arrival animation from top-right perch
  function showBird(task, reminderId) {
    currentTask = task;
    currentReminderId = reminderId;
    isFlyingReverse = false;
    closeQuickChat();

    // Trigger looping alarm experience with voice / tone until dismissed
    triggerAlarmExperience(task);

    // Populate note overlay
    if (noteEl) noteEl.style.display = "flex";
    if (noteTitle) noteTitle.textContent = task.title || "Task Reminder";
    const dueTxt = task.due_time ? task.due_time : (task.due_date ? task.due_date : "Today");
    if (noteDue) noteDue.textContent = `Due: ${dueTxt}`;

    // Populate action popup
    if (popupTitle) popupTitle.textContent = task.title || "Task Reminder";
    if (popupDue) {
      popupDue.textContent = task.due_date 
        ? `Due: ${task.due_date}${task.due_time ? ' at ' + task.due_time : ''}` 
        : "Pending";
    }

    if (actionPopup) actionPopup.style.display = "none";
    if (snoozeMenu) snoozeMenu.style.display = "none";

    // Reset flight wrapper transforms and styles
    if (flightWrapper) {
      flightWrapper.classList.remove("is-idle-perch", "is-edge-tucked", "is-flying-reverse", "is-landed");
      flightWrapper.style.transform = "";
      flightWrapper.style.left = "";
      flightWrapper.style.top = "";
      flightWrapper.style.opacity = "1";
      flightWrapper.style.transition = "";
      flightWrapper.style.animation = "";
    }

    const prefersReducedMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    if (prefersReducedMotion) {
      if (flightWrapper) {
        flightWrapper.style.display = "block";
        flightWrapper.classList.remove("is-flying");
        flightWrapper.classList.add("is-landed");
      }
    } else {
      if (flightWrapper) {
        flightWrapper.style.display = "block";
        flightWrapper.classList.remove("is-landed");
        flightWrapper.classList.add("is-flying");

        if (flightTimer) clearTimeout(flightTimer);
        flightTimer = setTimeout(() => {
          if (flightWrapper && !isFlyingReverse) {
            flightWrapper.classList.remove("is-flying");
            flightWrapper.classList.add("is-landed");
          }
        }, 3800);
      }
    }
  }

  // Smooth reverse flight departure when task is completed or snoozed: flies back to top-right perch
  function flyAwayReverse(callback) {
    if (isFlyingReverse) return;
    isFlyingReverse = true;
    stopAlarmAudioAndSpeech();
    if (flightTimer) clearTimeout(flightTimer);

    if (noteEl) noteEl.style.display = "none";
    if (actionPopup) actionPopup.style.display = "none";
    if (snoozeMenu) snoozeMenu.style.display = "none";

    if (flightWrapper) {
      const rect = flightWrapper.getBoundingClientRect();
      flightWrapper.classList.remove("is-landed", "is-flying", "is-idle-perch", "is-edge-tucked");
      flightWrapper.style.animation = "none";
      flightWrapper.style.left = `${rect.left}px`;
      flightWrapper.style.top = `${rect.top}px`;
      flightWrapper.style.transform = "none";
      flightWrapper.style.opacity = "1";

      flightWrapper.classList.add("is-flying-reverse");

      const targetX = getRestingEdgeX();
      const targetY = perchY;
      const dx = targetX - rect.left;
      const dy = targetY - rect.top;

      requestAnimationFrame(() => {
        flightWrapper.style.transition = "transform 1.35s cubic-bezier(0.25, 1, 0.4, 1), opacity 0.4s ease 0.95s";
        flightWrapper.style.transform = `translate3d(${dx}px, ${dy}px, 0) scale(0.56)`;
        flightWrapper.style.opacity = "0.52";
      });
    }

    setTimeout(() => {
      enterIdlePerch();
      if (callback) callback();
      // Notify main process so the next task in the sorted queue can arrive
      if (window.electronAPI && window.electronAPI.birdDeparted) {
        window.electronAPI.birdDeparted();
      }
    }, 1400);
  }

  // Dismiss active reminder / popups and stay quietly perched in top-right corner
  function hideBird() {
    closeQuickChat();
    enterIdlePerch();
  }

  // ========================================================
  // DRAG AND DROP BIRD WITH CURSOR
  // ========================================================
  if (birdActor) {
    birdActor.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return; // Left mouse click only
      if (isFlyingReverse) return;

      isDraggingBird = true;
      hasDraggedBird = false;
      mouseStartX = e.clientX;
      mouseStartY = e.clientY;

      const rect = flightWrapper.getBoundingClientRect();
      birdStartX = rect.left;
      birdStartY = rect.top;

      birdActor.classList.add("is-dragging");
      if (window.electronAPI) {
        window.electronAPI.setIgnoreMouseEvents(false);
      }
    });

    // Tap / click bird: Reminder options if reminder active, or Quick-Text mini chat when perched idle
    birdActor.addEventListener("click", (e) => {
      e.stopPropagation();
      if (hasDraggedBird) {
        hasDraggedBird = false;
        return;
      }

      if (!currentTask) {
        const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
        if (!isQcOpen) {
          openQuickChat();
        } else if (qcInput) {
          qcInput.focus();
        }
        return;
      }

      if (!actionPopup) return;
      const isVisible = actionPopup.style.display === "block";
      if (!isVisible) {
        const rect = flightWrapper.getBoundingClientRect();
        repositionPopup(rect.left, rect.top);
        actionPopup.style.display = "block";
        isMouseOverInteractive = true;
        updateMouseIgnore();
      } else {
        actionPopup.style.display = "none";
        if (snoozeMenu) snoozeMenu.style.display = "none";
      }
    });
  }

  function appendQuickMsg(text, roleClass) {
    if (!qcMessages) return null;
    const div = document.createElement("div");
    div.className = `qc-msg ${roleClass}`;
    div.textContent = text;
    qcMessages.appendChild(div);
    qcMessages.scrollTop = qcMessages.scrollHeight;
    return div;
  }

  function appendQuickReceipt(receipt) {
    if (!qcMessages || !receipt || !receipt.evidence) return;
    const div = document.createElement("div");
    div.className = "qc-receipt-badge";
    div.textContent = `✓ ${receipt.status || "done"}: ${receipt.evidence}`;
    qcMessages.appendChild(div);
    qcMessages.scrollTop = qcMessages.scrollHeight;
  }

  function renderQuickProposalCard(proposal) {
    if (!qcMessages || !proposal || !proposal.type) return;
    hasPendingQuickChatCard = true;

    const card = document.createElement("div");
    card.className = "qc-proposal-card";

    if (proposal.type === "task_proposal") {
      const titleEl = document.createElement("div");
      titleEl.className = "qc-proposal-title";
      titleEl.textContent = `📌 ${proposal.title || "Reminder"}`;
      card.appendChild(titleEl);

      const dueEl = document.createElement("div");
      dueEl.className = "qc-proposal-due";
      dueEl.textContent = proposal.display_due ? `📅 ${proposal.display_due}` : "📅 Ready to schedule";
      card.appendChild(dueEl);

      let chosenTime = proposal.due_time || undefined;
      if (proposal.is_ambiguous && Array.isArray(proposal.ambiguous_options) && proposal.ambiguous_options.length) {
        const ambRow = document.createElement("div");
        ambRow.className = "qc-ambig-row";
        proposal.ambiguous_options.forEach((opt) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "qc-card-btn qc-card-btn-choice";
          b.textContent = opt.label || opt.time || "Choose";
          b.addEventListener("click", (e) => {
            e.stopPropagation();
            ambRow.querySelectorAll(".qc-card-btn-choice").forEach((x) => x.classList.remove("selected"));
            b.classList.add("selected");
            chosenTime = opt.time;
            if (opt.display) dueEl.textContent = `📅 ${opt.display}`;
          });
          ambRow.appendChild(b);
        });
        card.appendChild(ambRow);
      }

      const suggested = Array.isArray(proposal.suggested_reminders) ? proposal.suggested_reminders : [];
      if (suggested.length > 0) {
        const remEl = document.createElement("div");
        remEl.className = "qc-proposal-rem";
        remEl.textContent = `🔔 Alerts: ${suggested.map((r) => r.label || r.time).join(", ")}`;
        card.appendChild(remEl);
      }

      const actions = document.createElement("div");
      actions.className = "qc-proposal-actions";
      const confirmBtn = document.createElement("button");
      confirmBtn.type = "button";
      confirmBtn.className = "qc-card-btn qc-card-btn-confirm";
      confirmBtn.textContent = "✓ Confirm";
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "qc-card-btn qc-card-btn-cancel";
      cancelBtn.textContent = "✕ Cancel";

      confirmBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        confirmBtn.disabled = true;
        cancelBtn.disabled = true;
        try {
          const res = await window.electronAPI.confirmTaskProposal({
            proposal_id: proposal.id,
            reminders: suggested,
            chosen_time: chosenTime
          });
          hasPendingQuickChatCard = false;
          if (res && res.ok && res.data && res.data.success) {
            actions.textContent = "✓ Confirmed & saved!";
            if (res.data.reply) appendQuickMsg(res.data.reply, "qc-ai");
          } else {
            actions.textContent = (res && res.data && res.data.reply) || "Could not confirm task.";
          }
        } catch (err) {
          hasPendingQuickChatCard = false;
          actions.textContent = `Error: ${err.message || err}`;
        }
      });

      cancelBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        confirmBtn.disabled = true;
        cancelBtn.disabled = true;
        try {
          await window.electronAPI.cancelTaskProposal();
        } catch (_) {}
        hasPendingQuickChatCard = false;
        actions.textContent = "✕ Cancelled";
      });

      actions.appendChild(confirmBtn);
      actions.appendChild(cancelBtn);
      card.appendChild(actions);
    } else if (proposal.type === "task_complete" || proposal.type === "task_delete" || proposal.type === "confirm_forget") {
      const titleEl = document.createElement("div");
      titleEl.className = "qc-proposal-title";
      titleEl.textContent = proposal.prompt || proposal.task_title || proposal.fact_text || "Confirm Action";
      card.appendChild(titleEl);

      const actions = document.createElement("div");
      actions.className = "qc-proposal-actions";
      const confirmBtn = document.createElement("button");
      confirmBtn.type = "button";
      confirmBtn.className = "qc-card-btn qc-card-btn-confirm";
      confirmBtn.textContent = "✓ Confirm";
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "qc-card-btn qc-card-btn-cancel";
      cancelBtn.textContent = "✕ Cancel";

      confirmBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        confirmBtn.disabled = true;
        cancelBtn.disabled = true;
        const res = await window.electronAPI.confirmAction("confirm");
        hasPendingQuickChatCard = false;
        actions.textContent = "✓ Confirmed";
        if (res && res.data && res.data.reply) appendQuickMsg(res.data.reply, "qc-ai");
      });

      cancelBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        confirmBtn.disabled = true;
        cancelBtn.disabled = true;
        await window.electronAPI.confirmAction("cancel");
        hasPendingQuickChatCard = false;
        actions.textContent = "✕ Cancelled";
      });

      actions.appendChild(confirmBtn);
      actions.appendChild(cancelBtn);
      card.appendChild(actions);
    } else if (proposal.type.startsWith("confirm_")) {
      const titleEl = document.createElement("div");
      titleEl.className = "qc-proposal-title";
      titleEl.textContent = `🛡️ ${proposal.action_title || "Confirm Action"}`;
      card.appendChild(titleEl);

      const bodyEl = document.createElement("div");
      bodyEl.className = "qc-proposal-rem";
      bodyEl.textContent = proposal.message || "";
      card.appendChild(bodyEl);

      const actions = document.createElement("div");
      actions.className = "qc-proposal-actions";
      const confirmBtn = document.createElement("button");
      confirmBtn.type = "button";
      confirmBtn.className = "qc-card-btn qc-card-btn-confirm";
      confirmBtn.textContent = "✓ Yes, proceed";
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "qc-card-btn qc-card-btn-cancel";
      cancelBtn.textContent = "✕ Cancel";

      confirmBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        confirmBtn.disabled = true;
        cancelBtn.disabled = true;
        actions.textContent = "✓ Confirmed";
        hasPendingQuickChatCard = false;
        await submitQuickChat("yes, proceed");
      });

      cancelBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        confirmBtn.disabled = true;
        cancelBtn.disabled = true;
        actions.textContent = "✕ Cancelled";
        hasPendingQuickChatCard = false;
        await submitQuickChat("cancel");
      });

      actions.appendChild(confirmBtn);
      actions.appendChild(cancelBtn);
      card.appendChild(actions);
    } else {
      hasPendingQuickChatCard = false;
      return;
    }

    qcMessages.appendChild(card);
    qcMessages.scrollTop = qcMessages.scrollHeight;
  }

  const AUTO_CLOSE_ACTION_TOOLS = new Set([
    "open_app", "open_url", "open_settings", "type_text", "type_input",
    "press_keys", "screen_interact", "screen_task", "android_screen_task",
    "coding_assistant", "desktop_screen_action", "accessibility_action",
    "scroll_forward", "scroll_backward", "press_back", "press_home",
    "media_control", "fast_local_relay", "fast_local_app", "fast_local_url",
    "fast_local_settings"
  ]);

  function shouldAutoCloseAfterResponse(data) {
    if (!data || data.proposal || hasPendingQuickChatCard) return false;
    const rec = data.action_receipt;
    if (!rec || rec.read_only) return false;
    const st = String(rec.status || "").toLowerCase();
    if (st === "failed" || st === "blocked" || st === "not_installed") return false;
    const t = String(rec.tool || "").toLowerCase();
    const r = String(rec.route || "").toLowerCase();
    return AUTO_CLOSE_ACTION_TOOLS.has(t) || AUTO_CLOSE_ACTION_TOOLS.has(r);
  }

  async function submitQuickChat(overrideMessage) {
    if (!qcInput || !qcSendBtn) return;
    const msg = (typeof overrideMessage === "string" ? overrideMessage : qcInput.value).trim();
    if (!msg) return;
    hasPendingQuickChatCard = false;
    isSubmittingQuickChat = true;
    if (typeof overrideMessage !== "string") {
      qcInput.value = "";
    }
    appendQuickMsg(msg, "qc-user");
    qcSendBtn.disabled = true;
    const thinkingEl = appendQuickMsg("Thinking...", "qc-ai");

    let autoClose = false;
    try {
      if (!window.electronAPI || typeof window.electronAPI.sendQuickChat !== "function") {
        if (thinkingEl) thinkingEl.textContent = "Quick chat bridge unavailable.";
        return;
      }
      const res = await window.electronAPI.sendQuickChat(msg);
      if (res && res.authRequired) {
        if (thinkingEl) thinkingEl.textContent = "Please log in inside the SINBHA app first (click 'App ↗' above).";
      } else if (res && res.ok && res.data) {
        const d = res.data;
        const replyText = d.reply || (d.proposal ? (d.proposal.message || "Please confirm below:") : "Done!");
        if (thinkingEl) thinkingEl.textContent = replyText;
        if (d.action_receipt) {
          appendQuickReceipt(d.action_receipt);
        }
        if (d.proposal) {
          renderQuickProposalCard(d.proposal);
        } else if (shouldAutoCloseAfterResponse(d)) {
          autoClose = true;
        }
      } else {
        if (thinkingEl) thinkingEl.textContent = (res && res.error) ? `Error: ${res.error}` : "Could not reach SINBHA server.";
      }
    } catch (err) {
      if (thinkingEl) thinkingEl.textContent = `Error: ${err.message || err}`;
    } finally {
      isSubmittingQuickChat = false;
      qcSendBtn.disabled = false;
      if (qcMessages) qcMessages.scrollTop = qcMessages.scrollHeight;
      if (autoClose) {
        setTimeout(() => closeQuickChat(), 220);
      } else if (qcInput && quickChatPopup && quickChatPopup.style.display === "flex") {
        qcInput.focus();
      }
    }
  }

  if (qcSendBtn) {
    qcSendBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      submitQuickChat();
    });
  }

  if (qcInput) {
    qcInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        e.stopPropagation();
        submitQuickChat();
      }
    });
  }

  if (qcCloseBtn) {
    qcCloseBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeQuickChat();
    });
  }

  if (qcOpenAppBtn) {
    qcOpenAppBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeQuickChat();
      if (window.electronAPI && window.electronAPI.openChatWindow) {
        window.electronAPI.openChatWindow();
      }
    });
  }

  window.addEventListener("mousemove", (e) => {
    if (!isDraggingBird || !flightWrapper) return;

    const dx = e.clientX - mouseStartX;
    const dy = e.clientY - mouseStartY;

    if (Math.hypot(dx, dy) > 14) {
      hasDraggedBird = true;

      // Cancel resting animation while actively dragging
      flightWrapper.classList.remove("is-flying", "is-landed", "is-idle-perch", "is-edge-tucked");
      flightWrapper.style.animation = "none";
      flightWrapper.style.transition = "none";
      flightWrapper.style.opacity = "1";
      clearTransparencyTimer();

      const birdW = currentTask ? 250 : 136;
      const birdH = currentTask ? 290 : 196;
      const clampedX = Math.max(-44, Math.min(window.innerWidth - birdW + 10, birdStartX + dx));
      const clampedY = Math.max(0, Math.min(window.innerHeight - birdH + 10, birdStartY + dy));

      flightWrapper.style.left = `${clampedX}px`;
      flightWrapper.style.top = `${clampedY}px`;
      flightWrapper.style.transform = "none";

      if (!currentTask) {
        perchY = clampPerchY(clampedY);
        syncBirdHitbox(clampedX, clampedY);
        if (quickChatPopup && quickChatPopup.style.display === "flex") {
          const qcLeft = Math.min(window.innerWidth - 356, Math.max(16, clampedX + 146));
          quickChatPopup.style.left = `${qcLeft}px`;
          quickChatPopup.style.top = `${Math.max(16, Math.min(window.innerHeight - 430, clampedY - 10))}px`;
        }
      }

      if (actionPopup && actionPopup.style.display === "block") {
        repositionPopup(clampedX, clampedY);
      }
    }
  });

  window.addEventListener("mouseup", () => {
    if (isDraggingBird) {
      isDraggingBird = false;
      if (birdActor) birdActor.classList.remove("is-dragging");
      if (hasDraggedBird && !currentTask) {
        flightWrapper.classList.add("is-idle-perch");
        const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
        if (!isQcOpen) {
          scheduleTransparencyTimerAfterClose();
        }
      }
      setTimeout(() => {
        const hovered = document.querySelectorAll(".interactive-area:hover");
        if (hovered.length === 0) {
          isMouseOverInteractive = false;
          updateMouseIgnore();
        }
      }, 80);
    }
  });

  // Close popup button
  if (closePopupBtn) {
    closePopupBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (actionPopup) actionPopup.style.display = "none";
      if (snoozeMenu) snoozeMenu.style.display = "none";
      isMouseOverInteractive = false;
      updateMouseIgnore();
    });
  }

  // Done button: Marks completed and bird flies back off-screen in reverse
  if (doneBtn) {
    doneBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!currentTask) return;
      const taskId = currentTask.id;
      if (window.electronAPI) {
        await window.electronAPI.markTaskDone(taskId);
      }
      flyAwayReverse();
    });
  }

  // Snooze dropdown toggle
  if (snoozeToggleBtn) {
    snoozeToggleBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!snoozeMenu) return;
      const isVis = snoozeMenu.style.display === "flex";
      snoozeMenu.style.display = isVis ? "none" : "flex";
      if (!isVis && snoozeMinsInput) {
        setTimeout(() => snoozeMinsInput.focus(), 50);
      }
    });
  }

  // Execute Snooze for custom or quick minutes
  async function executeSnooze(minutes) {
    if (!currentTask) return;
    const mins = parseInt(minutes, 10);
    if (isNaN(mins) || mins <= 0) return;
    const taskId = currentTask.id;

    if (window.electronAPI) {
      await window.electronAPI.snoozeReminder(taskId, mins);
    }

    flyAwayReverse();
  }

  // Custom Snooze submit button
  if (snoozeSubmitBtn) {
    snoozeSubmitBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const mins = snoozeMinsInput ? parseInt(snoozeMinsInput.value, 10) : 15;
      executeSnooze(mins || 15);
    });
  }

  // Enter key inside custom snooze input
  if (snoozeMinsInput) {
    snoozeMinsInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        const mins = parseInt(snoozeMinsInput.value, 10);
        executeSnooze(mins || 15);
      }
    });
  }

  // Quick Snooze chips
  document.querySelectorAll(".snooze-opt").forEach(opt => {
    opt.addEventListener("click", (e) => {
      e.stopPropagation();
      const mins = parseInt(opt.dataset.mins, 10);
      executeSnooze(mins);
    });
  });

  // Open Chat button
  if (chatBtn) {
    chatBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (window.electronAPI) {
        window.electronAPI.openChatWindow();
      }
      flyAwayReverse();
    });
  }

  // Close Quick Chat when user clicks outside the box or switches focus away (no inactivity timer)
  document.addEventListener("mousedown", (e) => {
    if (isDraggingBird || currentTask) return;
    if (Date.now() - lastQuickChatOpenAt < 250) return;
    const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
    if (!isQcOpen) return;
    const insideCard = quickChatPopup.contains(e.target);
    const insideBird = birdActor && birdActor.contains(e.target);
    if (!insideCard && !insideBird) {
      closeQuickChat();
    }
  });

  if (window.electronAPI && typeof window.electronAPI.onOpenQuickChat === "function") {
    window.electronAPI.onOpenQuickChat(() => {
      if (!currentTask) {
        openQuickChat();
      }
    });
  }

  if (window.electronAPI && typeof window.electronAPI.onCloseQuickChat === "function") {
    window.electronAPI.onCloseQuickChat(() => {
      const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
      if (isQcOpen && !hasPendingQuickChatCard) {
        closeQuickChat();
      }
    });
  }

  if (window.electronAPI && typeof window.electronAPI.onOverlayBlurred === "function") {
    window.electronAPI.onOverlayBlurred(() => {
      if (Date.now() - lastQuickChatOpenAt < 550) return;
      const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
      if (isQcOpen && !isDraggingBird && !isSubmittingQuickChat) {
        closeQuickChat();
      }
    });
  }

  window.addEventListener("resize", () => {
    perchY = clampPerchY(perchY);
    if (flightWrapper && !currentTask && !isDraggingBird && !isFlyingReverse) {
      const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
      flightWrapper.style.left = `${isQcOpen ? LEFT_POPPED_X : getRestingEdgeX()}px`;
      flightWrapper.style.top = `${perchY}px`;
      syncBirdHitbox();
    }
  });

  // Escape key dismisses bird popup immediately or halts active screen agent
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      hideBird();
      const frame = document.getElementById("screenAgentControlFrame");
      if (frame && frame.style.display !== "none") {
        if (window.electronAPI && typeof window.electronAPI.triggerEmergencyStop === "function") {
          window.electronAPI.triggerEmergencyStop();
        }
      }
    }
  });

  // Step C3a: Stop button click handler
  const stopAgentBtn = document.getElementById("screenAgentStopBtn");
  if (stopAgentBtn) {
    stopAgentBtn.addEventListener("click", () => {
      if (window.electronAPI && typeof window.electronAPI.triggerEmergencyStop === "function") {
        window.electronAPI.triggerEmergencyStop();
      }
    });
  }

  // Listen to IPC events from Electron Main
  if (window.electronAPI) {
    window.electronAPI.onShowBird((data) => {
      if (data && data.task) {
        showBird(data.task, data.reminder_id);
      }
    });

    window.electronAPI.onHideBird(() => {
      hideBird();
    });

    if (typeof window.electronAPI.onScreenAgentState === "function") {
      window.electronAPI.onScreenAgentState((state) => {
        const frame = document.getElementById("screenAgentControlFrame");
        const goalEl = document.getElementById("screenAgentGoalText");
        if (state && state.active) {
          const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
          if (isQcOpen && !hasPendingQuickChatCard) {
            closeQuickChat();
          }
        }
        if (frame) {
          frame.style.display = (state && state.active) ? "block" : "none";
          if (goalEl && state && state.goal) {
            goalEl.textContent = state.goal;
          }
        }
      });
    }

    if (typeof window.electronAPI.onVideoPlaybackMode === "function") {
      window.electronAPI.onVideoPlaybackMode((info) => {
        const active = Boolean(info && info.active);
        if (typeof info?.edgeOffsetPx === "number") {
          videoTuckedX = -Math.min(82, Math.max(38, Math.abs(Math.round(info.edgeOffsetPx))));
        }
        if (active === isVideoPlaybackMode) return;
        isVideoPlaybackMode = active;
        const isQcOpen = quickChatPopup && quickChatPopup.style.display === "flex";
        if (flightWrapper && !currentTask && !isDraggingBird && !isFlyingReverse && !isQcOpen) {
          perchY = clampPerchY(perchY);
          flightWrapper.style.left = `${getRestingEdgeX()}px`;
          flightWrapper.style.top = `${perchY}px`;
        }
      });
    }
  }
});
