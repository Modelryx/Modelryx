// Modelryx documentation site helpers. No dependencies.
(function () {
  "use strict";

  // Mobile navigation toggle.
  var toggle = document.querySelector(".nav-toggle");
  var nav = document.getElementById("site-nav");
  if (toggle && nav) {
    toggle.addEventListener("click", function () {
      var open = nav.classList.toggle("open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  // "On this page" table of contents built from the page's h2 headings.
  var toc = document.querySelector(".toc ol");
  var headings = Array.prototype.slice.call(document.querySelectorAll("main h2[id]"));
  if (toc && headings.length) {
    headings.forEach(function (h) {
      var li = document.createElement("li");
      var a = document.createElement("a");
      a.href = "#" + h.id;
      a.textContent = h.textContent;
      li.appendChild(a);
      toc.appendChild(li);
    });
    if ("IntersectionObserver" in window) {
      var links = toc.querySelectorAll("a");
      var observer = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          links.forEach(function (link) {
            link.classList.toggle("active", link.getAttribute("href") === "#" + entry.target.id);
          });
        });
      }, { rootMargin: "-80px 0px -70% 0px" });
      headings.forEach(function (h) { observer.observe(h); });
    }
  } else if (toc) {
    toc.parentElement.remove();
  }

  // Copy buttons on code blocks.
  document.querySelectorAll("pre > code").forEach(function (code) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "copy-btn";
    button.textContent = "Copy";
    button.addEventListener("click", function () {
      if (!navigator.clipboard) return;
      navigator.clipboard.writeText(code.innerText).then(function () {
        button.textContent = "Copied";
        setTimeout(function () { button.textContent = "Copy"; }, 1500);
      });
    });
    code.parentElement.appendChild(button);
  });

  // Downloads page: render worker packages from assets/downloads.js.
  var target = document.getElementById("downloads");
  var data = window.MODELRYX_DOWNLOADS;
  if (target && data && Array.isArray(data.workers)) {
    target.innerHTML = "";
    data.workers.forEach(function (worker) {
      target.appendChild(renderWorker(worker));
    });
  }

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderWorker(worker) {
    var available = (worker.packages || []).some(function (p) { return p.url; });
    var card = el("article", { "class": "dl-card", id: worker.id });
    var header = el("header");
    header.appendChild(el("h3", {}, worker.name));
    header.appendChild(el("span", { "class": "status " + (available ? "available" : "pending") },
      available ? "Version " + worker.version : "Package not yet published"));
    card.appendChild(header);
    if (worker.summary) card.appendChild(el("p", {}, worker.summary));

    var dl = el("dl");
    [["CAD system ID", worker.cadSystem], ["Formats", (worker.formats || []).join(", ")],
     ["Default port", worker.port], ["Runs on", worker.platform], ["Requires", worker.requires]]
      .forEach(function (row) {
        if (!row[1]) return;
        dl.appendChild(el("dt", {}, row[0]));
        dl.appendChild(el("dd", {}, String(row[1])));
      });
    card.appendChild(dl);

    var actions = el("div", { "class": "actions" });
    (worker.packages || []).forEach(function (pkg) {
      var link = el("a", { "class": "btn btn-brand" }, pkg.label);
      if (pkg.url) {
        link.href = pkg.url;
      } else {
        link.href = "#";
        link.setAttribute("aria-disabled", "true");
        link.className = "btn btn-outline";
        link.textContent = pkg.label + " (coming soon)";
      }
      actions.appendChild(link);
      if (pkg.url && pkg.sha256) actions.appendChild(el("div", { "class": "hash" }, "SHA-256: " + pkg.sha256));
    });
    if (worker.releaseNotes) {
      var notes = el("a", { "class": "btn btn-outline", href: worker.releaseNotes }, "Release notes");
      actions.appendChild(notes);
    }
    card.appendChild(actions);
    return card;
  }
})();
