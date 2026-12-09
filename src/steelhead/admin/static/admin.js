// Admin console interactions: custom selects, dialogs, raw reveal, pagination size.
(function () {
  "use strict";

  // -- custom select ---------------------------------------------------------
  // The native <select> stays in the DOM (form submission, no-JS fallback) but is
  // visually replaced by a button + listbox so the popup is styled too.

  function enhanceSelect(select) {
    if (select.dataset.enhanced === "1") {
      return;
    }
    var wrapper = document.createElement("div");
    wrapper.className = "select";
    select.parentNode.insertBefore(wrapper, select);
    wrapper.appendChild(select);
    select.classList.add("select-native", "is-enhanced");
    select.dataset.enhanced = "1";
    select.tabIndex = -1;

    var trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "input select-trigger";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    trigger.disabled = select.disabled;

    var value = document.createElement("span");
    value.className = "select-value";
    var arrow = document.createElement("span");
    arrow.className = "select-arrow";
    arrow.setAttribute("aria-hidden", "true");
    trigger.appendChild(value);
    trigger.appendChild(arrow);

    var list = document.createElement("ul");
    list.className = "select-list";
    list.setAttribute("role", "listbox");
    list.hidden = true;

    wrapper.appendChild(trigger);
    wrapper.appendChild(list);

    var activeIndex = -1;

    function optionNodes() {
      return Array.prototype.slice.call(list.children);
    }

    function render() {
      list.textContent = "";
      Array.prototype.forEach.call(select.options, function (option, index) {
        var item = document.createElement("li");
        item.className = "select-option";
        item.setAttribute("role", "option");
        item.dataset.index = String(index);
        item.textContent = option.textContent.trim();
        item.setAttribute("aria-selected", option.selected ? "true" : "false");
        if (option.disabled) {
          item.classList.add("is-disabled");
        }
        list.appendChild(item);
      });
      var selected = select.options[select.selectedIndex];
      value.textContent = selected ? selected.textContent.trim() : "";
    }

    function markActive(index) {
      var nodes = optionNodes();
      if (!nodes.length) {
        return;
      }
      activeIndex = (index + nodes.length) % nodes.length;
      nodes.forEach(function (node, position) {
        node.classList.toggle("is-active", position === activeIndex);
      });
      nodes[activeIndex].scrollIntoView({ block: "nearest" });
    }

    function open() {
      if (trigger.disabled) {
        return;
      }
      document.querySelectorAll(".select.is-open").forEach(function (other) {
        if (other !== wrapper) {
          other.classList.remove("is-open");
          other.querySelector(".select-list").hidden = true;
          other.querySelector(".select-trigger").setAttribute("aria-expanded", "false");
        }
      });
      wrapper.classList.add("is-open");
      list.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      markActive(select.selectedIndex);
    }

    function close() {
      wrapper.classList.remove("is-open");
      list.hidden = true;
      trigger.setAttribute("aria-expanded", "false");
      optionNodes().forEach(function (node) {
        node.classList.remove("is-active");
      });
      activeIndex = -1;
    }

    function choose(index) {
      var option = select.options[index];
      if (!option || option.disabled) {
        return;
      }
      select.selectedIndex = index;
      render();
      close();
      trigger.focus();
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    trigger.addEventListener("click", function () {
      if (wrapper.classList.contains("is-open")) {
        close();
      } else {
        open();
      }
    });

    trigger.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (!wrapper.classList.contains("is-open")) {
          open();
          return;
        }
        markActive(activeIndex + (event.key === "ArrowDown" ? 1 : -1));
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        if (wrapper.classList.contains("is-open") && activeIndex >= 0) {
          choose(activeIndex);
        } else {
          open();
        }
      } else if (event.key === "Escape") {
        close();
      }
    });

    list.addEventListener("click", function (event) {
      var item = event.target.closest(".select-option");
      if (!item) {
        return;
      }
      choose(Number(item.dataset.index));
    });

    select.addEventListener("change", render);
    render();
  }

  document.querySelectorAll("select.input").forEach(enhanceSelect);

  document.addEventListener("click", function (event) {
    document.querySelectorAll(".select.is-open").forEach(function (wrapper) {
      if (!wrapper.contains(event.target)) {
        wrapper.classList.remove("is-open");
        wrapper.querySelector(".select-list").hidden = true;
        wrapper.querySelector(".select-trigger").setAttribute("aria-expanded", "false");
      }
    });
  });

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") {
      return;
    }
    document.querySelectorAll(".select.is-open").forEach(function (wrapper) {
      wrapper.classList.remove("is-open");
      wrapper.querySelector(".select-list").hidden = true;
      wrapper.querySelector(".select-trigger").setAttribute("aria-expanded", "false");
    });
  });

  // -- pagination page size --------------------------------------------------

  document.querySelectorAll("[data-page-size]").forEach(function (select) {
    select.addEventListener("change", function () {
      window.location.href = select.dataset.url + "&page_size=" + encodeURIComponent(select.value);
    });
  });

  // -- dialogs ---------------------------------------------------------------

  document.querySelectorAll("[data-dialog]").forEach(function (trigger) {
    trigger.addEventListener("click", function () {
      var dialog = document.getElementById(trigger.dataset.dialog);
      if (dialog && typeof dialog.showModal === "function") {
        dialog.showModal();
      }
    });
  });

  document.querySelectorAll("[data-close]").forEach(function (button) {
    button.addEventListener("click", function () {
      var dialog = button.closest("dialog");
      if (dialog) {
        dialog.close();
      }
    });
  });

  // Purge stays disabled until the confirmation text matches PURGE or the item id.
  var confirmInput = document.querySelector("[data-confirm-for]");
  var purgeSubmit = document.querySelector("[data-purge-submit]");
  if (confirmInput && purgeSubmit) {
    var itemId = confirmInput.dataset.confirmFor;
    confirmInput.addEventListener("input", function () {
      var value = confirmInput.value.trim();
      purgeSubmit.disabled = value !== "PURGE" && value !== itemId;
    });
  }

  var revealButton = document.getElementById("reveal-button");
  if (revealButton) {
    revealButton.addEventListener("click", function () {
      var dialog = document.getElementById("dialog-raw");
      var target = document.getElementById("raw-text");
      if (!dialog || !target) {
        return;
      }
      revealButton.disabled = true;
      var body = new URLSearchParams();
      body.set("csrf_token", revealButton.dataset.csrf || "");
      fetch(revealButton.dataset.url, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body.toString(),
        credentials: "same-origin",
      })
        .then(function (response) {
          return response.json().then(function (payload) {
            if (!response.ok) {
              throw new Error((payload.error && payload.error.message) || "无法读取原文");
            }
            return payload;
          });
        })
        .then(function (payload) {
          target.textContent = payload.text || "（原文为空）";
          dialog.showModal();
        })
        .catch(function (error) {
          target.textContent = "读取失败：" + error.message;
          dialog.showModal();
        })
        .finally(function () {
          revealButton.disabled = false;
        });
    });
  }
})();
