// Admin console interactions: dialogs, raw reveal and purge confirmation.
(function () {
  "use strict";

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
