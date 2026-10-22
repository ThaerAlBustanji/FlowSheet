/*
 * Mapping review page: live sample previews, a duplicate-selection warning,
 * the "mapped" highlight, and loading feedback for the form's actions.
 * This only assists the user; the server validates every submitted mapping.
 */
(function () {
  "use strict";

  // Show the upload time in the viewer's own time zone.
  Array.prototype.forEach.call(document.querySelectorAll("time[data-local-time]"), function (element) {
    var date = new Date(element.getAttribute("datetime"));
    if (!isNaN(date.getTime())) {
      element.textContent = date.toLocaleString(undefined, {
        day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
      });
    }
  });

  var form = document.getElementById("mapping-form");
  var dataElement = document.getElementById("column-preview");
  var selects = Array.prototype.slice.call(document.querySelectorAll(".mapping-form select"));
  if (!form || !dataElement || selects.length === 0) {
    return;
  }

  var columns = {};
  JSON.parse(dataElement.textContent).forEach(function (column) {
    columns[String(column.index)] = column;
  });

  function rowOf(select) {
    return select.closest(".mapping-row");
  }

  function updatePreview(select) {
    var preview = document.getElementById(select.getAttribute("aria-describedby").split(" ")[0]);
    var column = columns[select.value];
    if (!column) {
      preview.textContent = "This field will be empty.";
    } else if (column.samples.length === 0) {
      preview.textContent = "This column has no values.";
    } else {
      preview.textContent = "Examples: " + column.samples.join(", ");
    }
  }

  function updateMapped(select) {
    select.closest(".mapping-choice").classList.toggle("is-mapped", select.value !== "");
  }

  function updateDuplicates() {
    var byColumn = {};
    selects.forEach(function (select) {
      if (select.value !== "") {
        (byColumn[select.value] = byColumn[select.value] || []).push(select);
      }
    });

    selects.forEach(function (select) {
      var warning = rowOf(select).querySelector("[data-duplicate-warning]");
      var sharing = (byColumn[select.value] || []).filter(function (other) {
        return other !== select;
      });
      rowOf(select).classList.toggle("is-duplicate", sharing.length > 0);
      warning.hidden = sharing.length === 0;
      warning.textContent = sharing.length
        ? "Also selected for " +
          sharing.map(function (other) { return other.dataset.fieldLabel; }).join(", ") +
          ". Each column can be used for only one field."
        : "";
    });
  }

  selects.forEach(function (select) {
    select.addEventListener("change", function () {
      updatePreview(select);
      updateMapped(select);
      updateDuplicates();
    });
  });
  updateDuplicates();

  // Loading feedback, and no double submissions. The clicked button is not disabled,
  // because a disabled submitter's action value would not be sent.
  var submitting = false;
  form.addEventListener("submit", function (event) {
    if (submitting) {
      event.preventDefault();
      return;
    }
    submitting = true;

    var submitter = event.submitter;
    if (submitter && submitter.dataset.loadingLabel) {
      submitter.classList.add("is-loading");
      submitter.setAttribute("aria-busy", "true");
      var label = submitter.querySelector(".button-label");
      if (label) {
        label.textContent = submitter.dataset.loadingLabel;
      }
    }
    if (submitter && submitter.value === "suggest") {
      var loading = document.getElementById("ai-loading");
      if (loading) {
        loading.hidden = false;
      }
    }
  });
})();
