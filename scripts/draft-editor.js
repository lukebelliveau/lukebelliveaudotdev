(function () {
  "use strict";

  var metaEl = document.getElementById("__draft-edit-meta");
  var article = document.querySelector("article");
  if (!metaEl || !article) return;

  var meta;
  try {
    meta = JSON.parse(metaEl.textContent || "{}");
  } catch (_) {
    return;
  }

  var SCROLL_KEY = "de-scroll:" + meta.path;
  var MODE_KEY = "de-mode";
  var AUTOSAVE_MS = 800;

  var state = {
    path: meta.path,
    file: meta.file || "",
    baseHash: meta.hash || "",
    undoDepth: meta.undoDepth || 0,
    redoDepth: meta.redoDepth || 0,
    editing: true,
    editVersion: 0,
    dirtyOrigins: new Set(),
    inFlight: false,
    queuedSave: false,
    saveTimer: null,
    conflict: false,
    savedRange: null,
    linkMode: false,
  };

  try {
    if (sessionStorage.getItem(MODE_KEY) === "read") {
      state.editing = false;
    }
    var savedScroll = sessionStorage.getItem(SCROLL_KEY);
    if (savedScroll !== null) {
      sessionStorage.removeItem(SCROLL_KEY);
      var y = parseInt(savedScroll, 10);
      if (!Number.isNaN(y) && y > 0) {
        window.scrollTo(0, y);
      }
    }
  } catch (_) {}

  // --- Helpers ---

  function getAllBlocks() {
    return Array.prototype.slice.call(article.querySelectorAll("[data-edit-origin]"));
  }

  function isBodyParagraph(el) {
    return (
      el &&
      el.tagName === "P" &&
      !el.classList.contains("subtitle") &&
      !el.classList.contains("meta") &&
      !el.classList.contains("draft-strip")
    );
  }

  function isRemovableBlock(el) {
    if (!el || !el.hasAttribute("data-edit-origin")) return false;
    if (isBodyParagraph(el)) return true;
    if (el.tagName === "LI") {
      var list = el.parentElement;
      return Boolean(list && list.querySelectorAll(":scope > li[data-edit-origin]").length > 1);
    }
    return false;
  }

  function isEmptyBlock(el) {
    if (!el) return true;
    if (el.querySelector("sup.note-ref")) return false;
    var clone = el.cloneNode(true);
    var sn = clone.querySelector(".sn-num");
    if (sn) sn.remove();
    return (clone.textContent || "").replace(/[\s\u00a0\u200b]+/g, "") === "";
  }

  function closestBlock(node) {
    var cur = node && node.nodeType === 3 ? node.parentElement : node;
    while (cur && cur !== article) {
      if (cur.hasAttribute && cur.hasAttribute("data-edit-origin")) return cur;
      cur = cur.parentElement;
    }
    return null;
  }

  function findAncestorTag(node, tagName, boundary) {
    var upper = tagName.toUpperCase();
    var cur = node && node.nodeType === 3 ? node.parentElement : node;
    while (cur && cur !== boundary && cur !== document.body) {
      if (cur.tagName === upper) return cur;
      cur = cur.parentElement;
    }
    return null;
  }

  function protectInlineDecorators(block) {
    var nonEdit = block.querySelectorAll(".sn-num, sup.note-ref");
    for (var i = 0; i < nonEdit.length; i++) {
      nonEdit[i].setAttribute("contenteditable", "false");
    }
    var codes = block.querySelectorAll("code");
    for (var j = 0; j < codes.length; j++) {
      codes[j].setAttribute("spellcheck", "false");
    }
  }

  function syncEmptyAttr(block) {
    if (!block) return;
    if (isRemovableBlock(block) && isEmptyBlock(block)) {
      block.setAttribute("data-empty", "true");
    } else {
      block.removeAttribute("data-empty");
    }
  }

  function setupBlock(block, editable) {
    if (editable) {
      block.setAttribute("contenteditable", "true");
      block.setAttribute("spellcheck", "true");
      if (isBodyParagraph(block)) {
        block.setAttribute("data-placeholder", "Write here… (Backspace to remove)");
      } else if (block.tagName === "LI") {
        block.setAttribute("data-placeholder", "List item…");
      }
      protectInlineDecorators(block);
      syncEmptyAttr(block);
    } else {
      block.removeAttribute("contenteditable");
      block.removeAttribute("spellcheck");
      block.removeAttribute("data-placeholder");
      block.removeAttribute("data-empty");
      var nonEdit = block.querySelectorAll(".sn-num, sup.note-ref");
      for (var i = 0; i < nonEdit.length; i++) {
        nonEdit[i].removeAttribute("contenteditable");
      }
    }
  }

  // --- Clean inline HTML serializer ---

  function escapeText(text) {
    return text
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function escapeAttr(val) {
    return val
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function serializeChildren(parent) {
    var out = "";
    var children = parent.childNodes;
    for (var i = 0; i < children.length; i++) {
      var node = children[i];
      if (node.nodeType === 3) {
        var txt = (node.nodeValue || "").replace(/\u200b/g, "");
        out += escapeText(txt);
      } else if (node.nodeType === 1) {
        var tag = node.tagName.toLowerCase();
        if (tag === "br") {
          out += "<br />";
          continue;
        }
        if (tag === "b" || tag === "strong") {
          var sInner = serializeChildren(node);
          if (sInner) out += "<strong>" + sInner + "</strong>";
        } else if (tag === "i" || tag === "em") {
          var eInner = serializeChildren(node);
          if (eInner) out += "<em>" + eInner + "</em>";
        } else if (tag === "code") {
          var cInner = serializeChildren(node);
          if (cInner) out += "<code>" + cInner + "</code>";
        } else if (tag === "a") {
          var href = (node.getAttribute("href") || "").trim();
          var aInner = serializeChildren(node);
          if (href && aInner) {
            var attrs = ' href="' + escapeAttr(href) + '"';
            var target = node.getAttribute("target");
            if (target === "_blank" || target === "_self") {
              attrs += ' target="' + escapeAttr(target) + '"';
            }
            var rel = node.getAttribute("rel");
            if (rel) {
              attrs += ' rel="' + escapeAttr(rel) + '"';
            }
            out += "<a" + attrs + ">" + aInner + "</a>";
          } else {
            out += aInner;
          }
        } else if (tag === "sup" && node.classList.contains("note-ref")) {
          out += '<sup class="note-ref">' + serializeChildren(node) + "</sup>";
        } else if (tag === "span" && node.classList.contains("sn-num")) {
          out += '<span class="sn-num">' + serializeChildren(node) + "</span>";
        } else if (tag === "span" || tag === "font") {
          var st = (node.getAttribute("style") || "").toLowerCase();
          var spInner = serializeChildren(node);
          if (/font-weight\s*:\s*(bold|[6-9]00)/.test(st) && spInner) {
            out += "<strong>" + spInner + "</strong>";
          } else if (/font-style\s*:\s*italic/.test(st) && spInner) {
            out += "<em>" + spInner + "</em>";
          } else {
            out += spInner;
          }
        } else if (tag !== "script" && tag !== "style") {
          out += serializeChildren(node);
        }
      }
    }
    return out;
  }

  function serializeBlock(el) {
    return serializeChildren(el)
      .replace(/ *<br \/> */gi, "<br />")
      .replace(/(?:<br \/>)+\s*$/i, "")
      .replace(/[\r\n\t]+/g, " ")
      .replace(/ {2,}/g, " ")
      .trim();
  }

  // --- Caret & selection utilities ---

  function isCaretAtStart(block) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return false;
    var range = sel.getRangeAt(0);
    var probe = document.createRange();
    probe.selectNodeContents(block);
    probe.setEnd(range.startContainer, range.startOffset);
    var beforeText = probe.toString().replace(/\u200b/g, "");
    if (beforeText.length > 0) return false;
    // Also ensure no non-text inline element precedes the caret (e.g. sup.note-ref).
    var frag = probe.cloneContents();
    if (frag.querySelector("sup.note-ref, .sn-num")) return false;
    return true;
  }

  function isCaretRightAfterSnNum(aside) {
    var sn = aside.querySelector(":scope > .sn-num");
    if (!sn) return false;
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || !sel.isCollapsed) return false;
    var range = sel.getRangeAt(0);
    var probe = document.createRange();
    probe.setStartAfter(sn);
    probe.setEnd(range.startContainer, range.startOffset);
    return probe.toString().replace(/[\s\u00a0\u200b]+/g, "") === "";
  }

  function placeCaretAtStart(el) {
    el.focus();
    var range = document.createRange();
    var sn = el.querySelector(":scope > .sn-num");
    if (sn) {
      range.setStartAfter(sn);
    } else {
      range.setStart(el, 0);
    }
    range.collapse(true);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  function placeCaretAtEnd(el) {
    el.focus();
    var range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(false);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // --- Dirty tracking & saving ---

  function markDirty(block) {
    if (!block) return;
    var origin = block.dataset.editOrigin;
    if (!origin) return;
    state.editVersion += 1;
    block._dirtyVersion = state.editVersion;
    state.dirtyOrigins.add(origin);
    state.conflict = false;
    updateHistoryButtons();
    setStatus("unsaved", "unsaved");
    scheduleSave(AUTOSAVE_MS);
  }

  function markOriginDirty(originId) {
    if (!originId) return;
    state.editVersion += 1;
    state.dirtyOrigins.add(originId);
    state.conflict = false;
    updateHistoryButtons();
    setStatus("unsaved", "unsaved");
    scheduleSave(AUTOSAVE_MS);
  }

  function scheduleSave(delayMs) {
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
    }
    state.saveTimer = setTimeout(function () {
      state.saveTimer = null;
      flushSave({ manual: false, force: false });
    }, delayMs);
  }

  function pruneEmptyBlocks(allowFocused) {
    var blocks = getAllBlocks();
    var active = document.activeElement;
    for (var i = 0; i < blocks.length; i++) {
      var el = blocks[i];
      if (!allowFocused && el === active) continue;
      if (isRemovableBlock(el) && isEmptyBlock(el)) {
        var origin = el.dataset.editOrigin;
        el.remove();
        markOriginDirty(origin);
      }
    }
  }

  function flushSave(opts) {
    opts = opts || {};
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    if (state.inFlight) {
      state.queuedSave = true;
      return;
    }

    var active = document.activeElement;
    // If the user just pressed Enter to create an empty paragraph and is still thinking inside it,
    // wait until they type or blur before auto-saving (manual Cmd+S prunes empty new blocks first).
    if (active && active.hasAttribute && active.hasAttribute("data-edit-origin")) {
      if (isRemovableBlock(active) && isEmptyBlock(active)) {
        if (!opts.manual) {
          return;
        }
        var prev = active.previousElementSibling;
        var origin = active.dataset.editOrigin;
        active.remove();
        markOriginDirty(origin);
        if (prev && prev.hasAttribute("data-edit-origin")) {
          placeCaretAtEnd(prev);
        }
      }
    }

    pruneEmptyBlocks(false);

    if (state.dirtyOrigins.size === 0) {
      if (!state.conflict) setStatus("saved", "saved");
      return;
    }

    var sentVersion = state.editVersion;
    var snapshotEls = getAllBlocks();
    var snapshotOrigins = Array.from(state.dirtyOrigins);

    var ops = {};
    for (var i = 0; i < snapshotOrigins.length; i++) {
      var originId = snapshotOrigins[i];
      var group = [];
      for (var j = 0; j < snapshotEls.length; j++) {
        var el = snapshotEls[j];
        if (el.dataset.editOrigin === originId) {
          group.push({
            tag: el.tagName.toLowerCase(),
            html: serializeBlock(el),
          });
        }
      }
      ops[originId] = group;
    }

    state.inFlight = true;
    setStatus("saving", "saving…");

    fetch("/__draft_edit/save", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Draft-Editor": "1",
      },
      body: JSON.stringify({
        path: state.path,
        baseHash: state.baseHash,
        force: Boolean(opts.force),
        ops: ops,
      }),
    })
      .then(function (res) {
        return res.json().then(function (data) {
          return { status: res.status, data: data };
        });
      })
      .then(function (result) {
        state.inFlight = false;
        var status = result.status;
        var data = result.data || {};

        if (status === 409) {
          state.conflict = true;
          setConflictStatus("changed on disk", true);
          return;
        }

        if (status < 200 || status >= 300 || !data.ok) {
          setErrorStatus(data.error || "save failed");
          return;
        }

        state.baseHash = data.hash || state.baseHash;
        state.undoDepth = data.undoDepth || 0;
        state.redoDepth = data.redoDepth || 0;
        state.conflict = false;
        updateHistoryButtons();

        // Re-bind snapshot elements to fresh block IDs returned by the server.
        var fresh = data.blocks || [];
        var rebindOk = fresh.length === snapshotEls.length;
        if (rebindOk) {
          for (var k = 0; k < fresh.length; k++) {
            if (snapshotEls[k].tagName.toLowerCase() !== fresh[k].tag) {
              rebindOk = false;
              break;
            }
          }
        }

        if (!rebindOk) {
          setConflictStatus("layout drifted", false);
          return;
        }

        var nextDirty = new Set();
        for (var m = 0; m < snapshotEls.length; m++) {
          var el = snapshotEls[m];
          var newId = fresh[m].id;
          el.dataset.editOrigin = newId;
          if (!el.isConnected) {
            // Deleted while save was in flight: make sure next save deletes it.
            nextDirty.add(newId);
          } else if ((el._dirtyVersion || 0) > sentVersion) {
            nextDirty.add(newId);
          }
        }

        // Propagate refreshed origin IDs to any blocks split off during flight.
        var liveNow = getAllBlocks();
        for (var n = 0; n < liveNow.length; n++) {
          var liveEl = liveNow[n];
          if (liveEl._splitFrom) {
            var parentOrigin = liveEl._splitFrom.dataset.editOrigin;
            liveEl.dataset.editOrigin = parentOrigin;
            delete liveEl._splitFrom;
            nextDirty.add(parentOrigin);
          } else if ((liveEl._dirtyVersion || 0) > sentVersion) {
            nextDirty.add(liveEl.dataset.editOrigin);
          }
        }

        state.dirtyOrigins = nextDirty;

        if (state.dirtyOrigins.size > 0 || state.queuedSave) {
          state.queuedSave = false;
          scheduleSave(200);
        } else {
          setStatus("saved", "saved ✓");
          setTimeout(function () {
            if (!state.inFlight && state.dirtyOrigins.size === 0 && !state.conflict) {
              setStatus("saved", "saved");
            }
          }, 1600);
        }
      })
      .catch(function () {
        state.inFlight = false;
        setErrorStatus("save failed");
      });
  }

  // --- Block splitting & merging ---

  function hasContentAfter(node, block) {
    var cur = node;
    while (cur && cur !== block) {
      var sib = cur.nextSibling;
      while (sib) {
        if (sib.nodeType === 3) {
          if ((sib.nodeValue || "").replace(/\u200b/g, "") !== "") return true;
        } else if (sib.nodeType === 1) {
          return true;
        }
        sib = sib.nextSibling;
      }
      cur = cur.parentNode;
    }
    return false;
  }

  function insertLineBreak(block) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return;
    var range = sel.getRangeAt(0);
    if (!block.contains(range.startContainer) || !block.contains(range.endContainer)) return;
    if (!range.collapsed) {
      range.deleteContents();
    }

    var br = document.createElement("br");
    range.insertNode(br);

    var caret = document.createRange();
    caret.setStartAfter(br);
    caret.collapse(true);

    // A trailing <br> alone has no visible line for the caret, so keep the
    // new line open with a zero-width space (stripped on serialize).
    if (!hasContentAfter(br, block)) {
      var zw = document.createTextNode("\u200b");
      br.parentNode.insertBefore(zw, br.nextSibling);
      caret.setStartAfter(zw);
      caret.collapse(true);
    }

    sel.removeAllRanges();
    sel.addRange(caret);
    syncEmptyAttr(block);
    markDirty(block);
    hideToolbar();
  }

  function splitBlock(block) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return;
    var range = sel.getRangeAt(0);
    if (!block.contains(range.startContainer) || !block.contains(range.endContainer)) return;

    if (!range.collapsed) {
      range.deleteContents();
    }

    var newTag = block.tagName === "LI" ? "li" : "p";

    // If pressing Enter at the very start of a non-empty paragraph or list item,
    // insert a fresh empty block above and focus it so existing text stays put.
    if ((isBodyParagraph(block) || block.tagName === "LI") && isCaretAtStart(block) && !isEmptyBlock(block)) {
      var aboveEl = document.createElement(newTag);
      aboveEl.dataset.editOrigin = block.dataset.editOrigin;
      if (state.inFlight) {
        aboveEl._splitFrom = block;
      }
      setupBlock(aboveEl, true);
      block.insertAdjacentElement("beforebegin", aboveEl);
      markDirty(block);
      markDirty(aboveEl);
      placeCaretAtStart(aboveEl);
      hideToolbar();
      return;
    }

    var tailRange = document.createRange();
    tailRange.setStart(range.endContainer, range.endOffset);
    tailRange.setEnd(block, block.childNodes.length);
    var tailFrag = tailRange.extractContents();

    var newEl = document.createElement(newTag);
    newEl.dataset.editOrigin = block.dataset.editOrigin;
    if (state.inFlight) {
      newEl._splitFrom = block;
    }
    newEl.appendChild(tailFrag);
    setupBlock(newEl, true);

    block.insertAdjacentElement("afterend", newEl);
    block.normalize();
    newEl.normalize();
    syncEmptyAttr(block);
    syncEmptyAttr(newEl);

    markDirty(block);
    markDirty(newEl);
    placeCaretAtStart(newEl);
    hideToolbar();
  }

  function mergeWithPrevious(block, prev) {
    var marker = document.createTextNode("\u200b");
    prev.appendChild(marker);

    while (block.firstChild) {
      prev.appendChild(block.firstChild);
    }

    var removedOrigin = block.dataset.editOrigin;
    block.remove();

    prev.focus();
    var range = document.createRange();
    range.setStartAfter(marker);
    range.collapse(true);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    marker.remove();
    prev.normalize();
    protectInlineDecorators(prev);

    markDirty(prev);
    markOriginDirty(removedOrigin);
    hideToolbar();
  }

  function deleteEmptyBlock(block) {
    var prev = block.previousElementSibling;
    var next = block.nextElementSibling;
    var removedOrigin = block.dataset.editOrigin;
    block.remove();
    markOriginDirty(removedOrigin);

    if (prev && prev.hasAttribute("data-edit-origin")) {
      placeCaretAtEnd(prev);
    } else if (next && next.hasAttribute("data-edit-origin")) {
      placeCaretAtStart(next);
    }
    hideToolbar();
  }

  // --- Inline formatting ---

  function applyExecFormat(cmd) {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return;
    var block = closestBlock(sel.getRangeAt(0).commonAncestorContainer);
    if (!block) return;
    document.execCommand(cmd, false, null);
    protectInlineDecorators(block);
    markDirty(block);
    updateToolbar();
  }

  function unwrapTagInFragment(frag, tagName) {
    var els = frag.querySelectorAll(tagName);
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      while (el.firstChild) {
        el.parentNode.insertBefore(el.firstChild, el);
      }
      el.remove();
    }
  }

  function toggleCode() {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return;
    var range = sel.getRangeAt(0);
    var block = closestBlock(range.commonAncestorContainer);
    if (!block) return;

    var startCode = findAncestorTag(range.startContainer, "code", block);
    var endCode = findAncestorTag(range.endContainer, "code", block);

    if (range.collapsed) {
      // Breakout of <code> cleanly when caret is collapsed inside it.
      if (startCode) {
        var r = document.createRange();
        r.setStartAfter(startCode);
        r.collapse(true);
        sel.removeAllRanges();
        sel.addRange(r);
      }
      return;
    }

    // Fully inside a single <code>: split/unwrap the selected range.
    if (startCode && startCode === endCode) {
      var beforeRange = document.createRange();
      beforeRange.selectNodeContents(startCode);
      beforeRange.setEnd(range.startContainer, range.startOffset);

      var afterRange = document.createRange();
      afterRange.selectNodeContents(startCode);
      afterRange.setStart(range.endContainer, range.endOffset);

      var beforeFrag = beforeRange.cloneContents();
      var midFrag = range.cloneContents();
      var afterFrag = afterRange.cloneContents();

      var replacement = document.createDocumentFragment();
      if (beforeFrag.textContent.length > 0) {
        var cBefore = document.createElement("code");
        cBefore.setAttribute("spellcheck", "false");
        cBefore.appendChild(beforeFrag);
        replacement.appendChild(cBefore);
      }

      var midSpan = document.createElement("span");
      midSpan.appendChild(midFrag);
      replacement.appendChild(midSpan);

      if (afterFrag.textContent.length > 0) {
        var cAfter = document.createElement("code");
        cAfter.setAttribute("spellcheck", "false");
        cAfter.appendChild(afterFrag);
        replacement.appendChild(cAfter);
      }

      startCode.parentNode.replaceChild(replacement, startCode);

      // Unwrap temporary span and keep its contents selected.
      var newRange = document.createRange();
      var firstMid = midSpan.firstChild;
      var lastMid = midSpan.lastChild;
      while (midSpan.firstChild) {
        midSpan.parentNode.insertBefore(midSpan.firstChild, midSpan);
      }
      midSpan.remove();

      if (firstMid && lastMid) {
        newRange.setStartBefore(firstMid);
        newRange.setEndAfter(lastMid);
        sel.removeAllRanges();
        sel.addRange(newRange);
      }
      block.normalize();
      markDirty(block);
      updateToolbar();
      return;
    }

    // Otherwise wrap selected range in <code> (refuse if selection spans protected decorators).
    var testFrag = range.cloneContents();
    if (testFrag.querySelector(".sn-num, sup.note-ref")) return;

    var frag = range.extractContents();
    unwrapTagInFragment(frag, "code");
    var codeEl = document.createElement("code");
    codeEl.setAttribute("spellcheck", "false");
    codeEl.appendChild(frag);
    range.insertNode(codeEl);

    var selRange = document.createRange();
    selRange.selectNodeContents(codeEl);
    sel.removeAllRanges();
    sel.addRange(selRange);

    block.normalize();
    markDirty(block);
    updateToolbar();
  }

  // --- Link editor ---

  function openLinkEditor() {
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount) return;
    var range = sel.getRangeAt(0);
    var block = closestBlock(range.commonAncestorContainer);
    if (!block) return;

    var existingLink = findAncestorTag(range.commonAncestorContainer, "a", block);
    if (range.collapsed && !existingLink) return;

    state.savedRange = range.cloneRange();
    state.linkMode = true;

    positionToolbar(range);
    fmtButtonsWrap.hidden = true;
    linkForm.hidden = false;
    linkInput.value = existingLink ? existingLink.getAttribute("href") || "" : "";
    unlinkBtn.hidden = !existingLink;
    fmtBar.hidden = false;
    linkInput.focus();
    linkInput.select();
  }

  function closeLinkEditor(restoreSelection) {
    state.linkMode = false;
    linkForm.hidden = true;
    fmtButtonsWrap.hidden = false;
    if (restoreSelection && state.savedRange) {
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(state.savedRange);
    }
    state.savedRange = null;
    updateToolbar();
  }

  function applyLink(rawHref) {
    var href = (rawHref || "").trim();
    var range = state.savedRange;
    if (!range) {
      closeLinkEditor(false);
      return;
    }

    var block = closestBlock(range.commonAncestorContainer);
    if (!block) {
      closeLinkEditor(false);
      return;
    }

    var existing = findAncestorTag(range.commonAncestorContainer, "a", block);
    if (!href) {
      if (existing) {
        unwrapLink(existing, block);
      }
      closeLinkEditor(false);
      return;
    }

    if (!/^(https?:\/\/|mailto:|\/|#)/i.test(href)) {
      href = "https://" + href;
    }

    if (existing) {
      existing.setAttribute("href", href);
      markDirty(block);
      closeLinkEditor(true);
      return;
    }

    var testFrag = range.cloneContents();
    if (testFrag.querySelector(".sn-num, sup.note-ref")) {
      closeLinkEditor(true);
      return;
    }

    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);

    var frag = range.extractContents();
    unwrapTagInFragment(frag, "a");
    var a = document.createElement("a");
    a.setAttribute("href", href);
    a.appendChild(frag);
    range.insertNode(a);

    var after = document.createRange();
    after.selectNodeContents(a);
    sel.removeAllRanges();
    sel.addRange(after);

    block.normalize();
    markDirty(block);
    state.savedRange = null;
    closeLinkEditor(false);
  }

  function unwrapLink(linkEl, block) {
    var first = linkEl.firstChild;
    var last = linkEl.lastChild;
    while (linkEl.firstChild) {
      linkEl.parentNode.insertBefore(linkEl.firstChild, linkEl);
    }
    linkEl.remove();
    if (first && last) {
      var r = document.createRange();
      r.setStartBefore(first);
      r.setEndAfter(last);
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
    }
    block.normalize();
    markDirty(block);
  }

  // --- UI Chrome (status pill + help + selection toolbar) ---

  var bar = document.createElement("div");
  bar.className = "de-bar";
  bar.setAttribute("role", "region");
  bar.setAttribute("aria-label", "Draft editor controls");

  var toggleBtn = document.createElement("button");
  toggleBtn.type = "button";
  toggleBtn.className = "de-toggle";
  var dot = document.createElement("span");
  dot.className = "de-dot";
  var toggleLabel = document.createElement("span");
  toggleBtn.appendChild(dot);
  toggleBtn.appendChild(toggleLabel);

  var sep1 = document.createElement("span");
  sep1.className = "de-sep";

  var statusEl = document.createElement("span");
  statusEl.className = "de-status";
  statusEl.dataset.state = "saved";
  statusEl.textContent = "saved";

  var sep2 = document.createElement("span");
  sep2.className = "de-sep";

  var undoBtn = document.createElement("button");
  undoBtn.type = "button";
  undoBtn.textContent = "undo";
  undoBtn.title = "Revert to previous saved snapshot";

  var redoBtn = document.createElement("button");
  redoBtn.type = "button";
  redoBtn.textContent = "redo";
  redoBtn.title = "Re-apply undone snapshot";
  redoBtn.hidden = true;

  var helpBtn = document.createElement("button");
  helpBtn.type = "button";
  helpBtn.textContent = "?";
  helpBtn.title = "Editor shortcuts";
  helpBtn.setAttribute("aria-expanded", "false");

  bar.appendChild(toggleBtn);
  bar.appendChild(sep1);
  bar.appendChild(statusEl);
  bar.appendChild(sep2);
  bar.appendChild(undoBtn);
  bar.appendChild(redoBtn);
  bar.appendChild(helpBtn);
  document.body.appendChild(bar);

  // Help popover
  var helpEl = document.createElement("div");
  helpEl.className = "de-help";
  helpEl.hidden = true;
  var helpTitle = document.createElement("p");
  helpTitle.className = "de-help-title";
  helpTitle.textContent = state.file || state.path;
  helpEl.appendChild(helpTitle);

  var helpList = document.createElement("dl");
  var shortcuts = [
    ["Click text", "Edit in place (auto-saves)"],
    ["⌘S", "Save immediately"],
    ["⌘B / ⌘I", "Bold / italic"],
    ["⌘E or ⌘`", "Toggle inline code"],
    ["⌘K", "Add or edit link"],
    ["Enter", "Split paragraph or list item"],
    ["Shift+Enter", "Insert line break"],
    ["Esc", "Exit current block"],
    ["⌘-click", "Open link while editing"],
  ];
  for (var s = 0; s < shortcuts.length; s++) {
    var dt = document.createElement("dt");
    dt.textContent = shortcuts[s][0];
    var dd = document.createElement("dd");
    dd.textContent = shortcuts[s][1];
    helpList.appendChild(dt);
    helpList.appendChild(dd);
  }
  helpEl.appendChild(helpList);
  document.body.appendChild(helpEl);

  // Floating selection toolbar
  var fmtBar = document.createElement("div");
  fmtBar.className = "de-fmt";
  fmtBar.hidden = true;

  var fmtButtonsWrap = document.createElement("span");
  fmtButtonsWrap.style.display = "inline-flex";
  fmtButtonsWrap.style.gap = "2px";

  function makeFmtBtn(cmd, label, title) {
    var b = document.createElement("button");
    b.type = "button";
    b.dataset.cmd = cmd;
    b.textContent = label;
    b.title = title;
    b.addEventListener("mousedown", function (e) {
      e.preventDefault();
    });
    return b;
  }

  var btnBold = makeFmtBtn("bold", "B", "Bold (⌘B)");
  var btnItalic = makeFmtBtn("italic", "I", "Italic (⌘I)");
  var btnCode = makeFmtBtn("code", "<>", "Inline code (⌘E or ⌘`)");
  var btnLink = makeFmtBtn("link", "link", "Add / edit link (⌘K)");

  btnBold.addEventListener("click", function () { applyExecFormat("bold"); });
  btnItalic.addEventListener("click", function () { applyExecFormat("italic"); });
  btnCode.addEventListener("click", function () { toggleCode(); });
  btnLink.addEventListener("click", function () { openLinkEditor(); });

  fmtButtonsWrap.appendChild(btnBold);
  fmtButtonsWrap.appendChild(btnItalic);
  fmtButtonsWrap.appendChild(btnCode);
  fmtButtonsWrap.appendChild(btnLink);

  var linkForm = document.createElement("form");
  linkForm.className = "de-link-form";
  linkForm.hidden = true;

  var linkInput = document.createElement("input");
  linkInput.type = "text";
  linkInput.className = "de-link-input";
  linkInput.placeholder = "https://...";
  linkInput.setAttribute("aria-label", "Link URL");

  var linkApplyBtn = document.createElement("button");
  linkApplyBtn.type = "submit";
  linkApplyBtn.textContent = "ok";
  linkApplyBtn.title = "Apply link";

  var unlinkBtn = document.createElement("button");
  unlinkBtn.type = "button";
  unlinkBtn.textContent = "×";
  unlinkBtn.title = "Remove link";
  unlinkBtn.hidden = true;

  linkForm.appendChild(linkInput);
  linkForm.appendChild(linkApplyBtn);
  linkForm.appendChild(unlinkBtn);

  linkForm.addEventListener("submit", function (e) {
    e.preventDefault();
    applyLink(linkInput.value);
  });
  unlinkBtn.addEventListener("click", function () {
    applyLink("");
  });
  linkInput.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      e.preventDefault();
      closeLinkEditor(true);
    }
  });

  fmtBar.appendChild(fmtButtonsWrap);
  fmtBar.appendChild(linkForm);
  document.body.appendChild(fmtBar);

  function setStatus(kind, label) {
    statusEl.dataset.state = kind;
    statusEl.textContent = label;
  }

  function setErrorStatus(msg) {
    statusEl.dataset.state = "error";
    statusEl.textContent = "";
    statusEl.appendChild(document.createTextNode(msg + " "));
    var retry = document.createElement("button");
    retry.type = "button";
    retry.className = "de-action";
    retry.textContent = "retry";
    retry.addEventListener("click", function () {
      flushSave({ manual: true, force: false });
    });
    statusEl.appendChild(retry);
  }

  function setConflictStatus(msg, allowForce) {
    statusEl.dataset.state = "conflict";
    statusEl.textContent = "";
    statusEl.appendChild(document.createTextNode(msg + " "));
    var reloadBtn = document.createElement("button");
    reloadBtn.type = "button";
    reloadBtn.className = "de-action";
    reloadBtn.textContent = "reload";
    reloadBtn.addEventListener("click", function () {
      reloadPreservingScroll();
    });
    statusEl.appendChild(reloadBtn);

    if (allowForce) {
      var forceBtn = document.createElement("button");
      forceBtn.type = "button";
      forceBtn.className = "de-action";
      forceBtn.textContent = "overwrite";
      forceBtn.addEventListener("click", function () {
        flushSave({ manual: true, force: true });
      });
      statusEl.appendChild(forceBtn);
    }
  }

  function updateHistoryButtons() {
    undoBtn.disabled = state.undoDepth <= 0 && state.dirtyOrigins.size === 0;
    redoBtn.hidden = state.redoDepth <= 0;
    redoBtn.disabled = state.redoDepth <= 0;
  }

  function reloadPreservingScroll() {
    try {
      sessionStorage.setItem(SCROLL_KEY, String(window.scrollY));
    } catch (_) {}
    window.location.reload();
  }

  function runHistoryStep(direction) {
    if (state.inFlight) return;
    if (direction === "undo" && state.dirtyOrigins.size > 0) {
      if (state.saveTimer) {
        clearTimeout(state.saveTimer);
        state.saveTimer = null;
      }
      state.dirtyOrigins.clear();
      reloadPreservingScroll();
      return;
    }
    if (state.dirtyOrigins.size > 0) {
      flushSave({ manual: true, force: false });
      return;
    }
    setStatus("saving", direction === "undo" ? "undoing…" : "redoing…");
    fetch("/__draft_edit/" + direction, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Draft-Editor": "1",
      },
      body: JSON.stringify({
        path: state.path,
        baseHash: state.baseHash,
      }),
    })
      .then(function (res) {
        return res.json().then(function (data) {
          return { status: res.status, data: data };
        });
      })
      .then(function (result) {
        if (result.status === 409) {
          setConflictStatus("changed on disk", false);
          return;
        }
        if (result.status < 200 || result.status >= 300 || !result.data.ok) {
          setErrorStatus((result.data && result.data.error) || direction + " failed");
          return;
        }
        reloadPreservingScroll();
      })
      .catch(function () {
        setErrorStatus(direction + " failed");
      });
  }

  function setEditingMode(enabled) {
    state.editing = enabled;
    document.documentElement.classList.toggle("draft-editing", enabled);
    toggleBtn.setAttribute("aria-pressed", enabled ? "true" : "false");
    toggleLabel.textContent = enabled ? "editing" : "reading";
    try {
      sessionStorage.setItem(MODE_KEY, enabled ? "edit" : "read");
    } catch (_) {}

    var blocks = getAllBlocks();
    for (var i = 0; i < blocks.length; i++) {
      setupBlock(blocks[i], enabled);
    }
    if (!enabled) {
      hideToolbar();
      if (state.dirtyOrigins.size > 0) {
        flushSave({ manual: true, force: false });
      }
    }
  }

  function positionToolbar(range) {
    var rect = range.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) return;
    var left = rect.left + rect.width / 2;
    var top = rect.top - 8;
    var pad = 96;
    left = Math.max(pad, Math.min(window.innerWidth - pad, left));
    if (top < 44) {
      top = rect.bottom + 40;
    }
    fmtBar.style.left = left + "px";
    fmtBar.style.top = top + "px";
  }

  function hideToolbar() {
    if (state.linkMode) return;
    fmtBar.hidden = true;
  }

  function updateToolbar() {
    if (!state.editing || state.linkMode) return;
    var sel = window.getSelection();
    if (!sel || !sel.rangeCount || sel.isCollapsed) {
      fmtBar.hidden = true;
      return;
    }
    var range = sel.getRangeAt(0);
    var startBlock = closestBlock(range.startContainer);
    var endBlock = closestBlock(range.endContainer);
    if (!startBlock || startBlock !== endBlock) {
      fmtBar.hidden = true;
      return;
    }
    if (!sel.toString().trim()) {
      fmtBar.hidden = true;
      return;
    }

    var common = range.commonAncestorContainer;
    btnBold.dataset.active = String(Boolean(findAncestorTag(common, "strong", startBlock) || findAncestorTag(common, "b", startBlock)));
    btnItalic.dataset.active = String(Boolean(findAncestorTag(common, "em", startBlock) || findAncestorTag(common, "i", startBlock)));
    btnCode.dataset.active = String(Boolean(findAncestorTag(common, "code", startBlock)));
    btnLink.dataset.active = String(Boolean(findAncestorTag(common, "a", startBlock)));

    positionToolbar(range);
    fmtBar.hidden = false;
  }

  // --- Event wiring ---

  toggleBtn.addEventListener("click", function () {
    setEditingMode(!state.editing);
  });

  undoBtn.addEventListener("click", function () {
    runHistoryStep("undo");
  });

  redoBtn.addEventListener("click", function () {
    runHistoryStep("redo");
  });

  helpBtn.addEventListener("click", function () {
    var nextHidden = !helpEl.hidden;
    helpEl.hidden = nextHidden;
    helpBtn.setAttribute("aria-expanded", nextHidden ? "false" : "true");
  });

  document.addEventListener("click", function (e) {
    if (!helpEl.hidden && !helpEl.contains(e.target) && e.target !== helpBtn) {
      helpEl.hidden = true;
      helpBtn.setAttribute("aria-expanded", "false");
    }
    if (state.linkMode && !fmtBar.contains(e.target)) {
      closeLinkEditor(false);
    }
  });

  article.addEventListener("input", function (e) {
    if (!state.editing) return;
    var block = closestBlock(e.target);
    if (!block) return;
    protectInlineDecorators(block);
    syncEmptyAttr(block);
    markDirty(block);
  });

  article.addEventListener("paste", function (e) {
    if (!state.editing) return;
    var block = closestBlock(e.target);
    if (!block) return;
    e.preventDefault();
    var text = (e.clipboardData || window.clipboardData).getData("text/plain") || "";
    text = text.replace(/[\r\n\t]+/g, " ").replace(/ {2,}/g, " ");
    if (!text) return;
    if (!document.execCommand("insertText", false, text)) {
      var sel = window.getSelection();
      if (sel && sel.rangeCount) {
        var r = sel.getRangeAt(0);
        r.deleteContents();
        var tn = document.createTextNode(text);
        r.insertNode(tn);
        r.setStartAfter(tn);
        r.collapse(true);
        sel.removeAllRanges();
        sel.addRange(r);
      }
    }
    markDirty(block);
  });

  article.addEventListener("click", function (e) {
    if (!state.editing) return;
    var link = e.target && e.target.closest ? e.target.closest("a") : null;
    if (!link) return;
    var block = closestBlock(link);
    if (!block) return;
    e.preventDefault();
    if (e.metaKey || e.ctrlKey) {
      window.open(link.href, "_blank", "noopener");
    }
  });

  article.addEventListener("focusout", function (e) {
    if (!state.editing) return;
    var block = closestBlock(e.target);
    if (!block) return;
    // Wait a tick in case focus moved to the inline link form.
    setTimeout(function () {
      if (state.linkMode) return;
      if (isRemovableBlock(block) && isEmptyBlock(block) && document.activeElement !== block) {
        var origin = block.dataset.editOrigin;
        block.remove();
        markOriginDirty(origin);
      }
      if (state.dirtyOrigins.size > 0) {
        scheduleSave(150);
      }
    }, 80);
  });

  article.addEventListener("keydown", function (e) {
    if (!state.editing) return;
    var block = closestBlock(e.target);
    if (!block) return;

    var mod = e.metaKey || e.ctrlKey;

    if (mod && e.key.toLowerCase() === "s") {
      e.preventDefault();
      flushSave({ manual: true, force: false });
      return;
    }
    if (mod && !e.shiftKey && e.key.toLowerCase() === "b") {
      e.preventDefault();
      applyExecFormat("bold");
      return;
    }
    if (mod && !e.shiftKey && e.key.toLowerCase() === "i") {
      e.preventDefault();
      applyExecFormat("italic");
      return;
    }
    if (mod && !e.shiftKey && (e.key.toLowerCase() === "e" || e.key === "`")) {
      e.preventDefault();
      toggleCode();
      return;
    }
    if (mod && !e.shiftKey && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openLinkEditor();
      return;
    }
    if (e.key === "Escape") {
      e.preventDefault();
      hideToolbar();
      block.blur();
      return;
    }

    if (e.key === "Enter") {
      e.preventDefault();
      if (e.shiftKey) {
        insertLineBreak(block);
        return;
      }
      if (isBodyParagraph(block) || block.tagName === "LI" || /^H[234]$/.test(block.tagName)) {
        splitBlock(block);
      }
      return;
    }

    if (e.key === "Backspace") {
      if (block.tagName === "ASIDE" && block.classList.contains("sidenote")) {
        if (isCaretRightAfterSnNum(block)) {
          e.preventDefault();
          return;
        }
      }
      if (isCaretAtStart(block)) {
        if (isRemovableBlock(block) && isEmptyBlock(block)) {
          e.preventDefault();
          deleteEmptyBlock(block);
          return;
        }
        var prev = block.previousElementSibling;
        if (isBodyParagraph(block) && isBodyParagraph(prev)) {
          e.preventDefault();
          mergeWithPrevious(block, prev);
          return;
        }
        if (block.tagName === "LI" && prev && prev.tagName === "LI") {
          e.preventDefault();
          mergeWithPrevious(block, prev);
          return;
        }
      }
    }

    if (e.key === "ArrowRight" && !e.shiftKey && !mod) {
      var sel = window.getSelection();
      if (sel && sel.rangeCount && sel.isCollapsed) {
        var r = sel.getRangeAt(0);
        var codeEl = findAncestorTag(r.startContainer, "code", block);
        if (codeEl) {
          var endProbe = document.createRange();
          endProbe.selectNodeContents(codeEl);
          endProbe.setStart(r.startContainer, r.startOffset);
          var trailing = codeEl.nextSibling;
          var atBlockEnd =
            !trailing ||
            (trailing.nodeType === 3 && !(trailing.nodeValue || "").trim() && !trailing.nextSibling);
          if (endProbe.toString().length === 0 && atBlockEnd) {
            e.preventDefault();
            var sp = document.createTextNode("\u00a0");
            if (codeEl.nextSibling) {
              codeEl.parentNode.insertBefore(sp, codeEl.nextSibling);
            } else {
              codeEl.parentNode.appendChild(sp);
            }
            var out = document.createRange();
            out.setStart(sp, 0);
            out.setEnd(sp, 1);
            sel.removeAllRanges();
            sel.addRange(out);
            document.execCommand("insertText", false, " ");
            markDirty(block);
          }
        }
      }
    }
  });

  // Global Cmd+S when not focused inside a block
  document.addEventListener("keydown", function (e) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      flushSave({ manual: true, force: false });
    }
  });

  document.addEventListener("selectionchange", function () {
    updateToolbar();
  });

  window.addEventListener(
    "scroll",
    function () {
      if (!fmtBar.hidden && !state.linkMode) {
        updateToolbar();
      }
    },
    { passive: true }
  );

  // Check if file changed externally when returning to this tab
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState !== "visible") return;
    if (state.inFlight || state.dirtyOrigins.size > 0) return;
    fetch("/__draft_edit/stat?path=" + encodeURIComponent(state.path), {
      cache: "no-store",
    })
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (data) {
        if (!data) return;
        state.undoDepth = data.undoDepth || 0;
        state.redoDepth = data.redoDepth || 0;
        updateHistoryButtons();
        if (data.hash && state.baseHash && data.hash !== state.baseHash) {
          state.conflict = true;
          setConflictStatus("updated on disk", false);
        }
      })
      .catch(function () {});
  });

  window.addEventListener("beforeunload", function (e) {
    if (state.dirtyOrigins.size > 0 || state.inFlight) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  // Boot
  updateHistoryButtons();
  setEditingMode(state.editing);
})();
