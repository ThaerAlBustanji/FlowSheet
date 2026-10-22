(function () {
  "use strict";

  var JOB_ID_PLACEHOLDER = "00000000-0000-0000-0000-000000000000";
  var requestJson = window.FlowSheetApi.requestJson;
  var errorMessage = window.FlowSheetApi.errorMessage;
  var NETWORK_ERROR = window.FlowSheetApi.NETWORK_ERROR;

  var form = document.getElementById("upload-form");
  if (!form) {
    return;
  }

  var uploadUrl = form.dataset.uploadUrl;
  var analyzeUrlTemplate = form.dataset.analyzeUrl;
  var resultsUrlTemplate = form.dataset.resultsUrl;
  var maxSize = Number(form.dataset.maxSize);

  var dropzone = document.getElementById("dropzone");
  var fileInput = document.getElementById("file-input");
  var selectedFile = document.getElementById("selected-file");
  var selectedName = document.getElementById("selected-name");
  var selectedSize = document.getElementById("selected-size");
  var clearButton = document.getElementById("clear-file");
  var uploadButton = document.getElementById("upload-button");
  var uploadLabel = uploadButton.querySelector(".button-label");
  var statusBox = document.getElementById("status");

  var successPanel = document.getElementById("upload-success");
  var successText = document.getElementById("upload-success-text");
  var successLink = document.getElementById("upload-success-link");

  var recentList = document.getElementById("recent-list");
  var recentEmpty = document.getElementById("recent-empty");
  var recentLimit = Number(recentList.dataset.limit) || 8;

  var currentFile = null;
  var busy = false;

  // ---- Helpers ----------------------------------------------------------

  function csrfToken() {
    var input = form.querySelector("input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  function formatSize(bytes) {
    if (bytes < 1024) {
      return bytes + " B";
    }
    if (bytes < 1024 * 1024) {
      return (bytes / 1024).toFixed(1) + " KB";
    }
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  function setStatus(kind, message) {
    statusBox.hidden = !message;
    statusBox.textContent = message || "";
    statusBox.classList.toggle("is-success", kind === "success");
    statusBox.classList.toggle("is-error", kind === "error");
  }

  function setBusy(isBusy, label) {
    busy = isBusy;
    uploadButton.classList.toggle("is-loading", isBusy);
    uploadButton.disabled = isBusy || !currentFile;
    clearButton.disabled = isBusy;
    fileInput.disabled = isBusy;
    dropzone.classList.toggle("is-disabled", isBusy);
    dropzone.setAttribute("aria-disabled", isBusy ? "true" : "false");
    uploadLabel.textContent = label || "Upload File";
  }

  // Validate in the browser for quick feedback; the server enforces the same rules.
  function clientValidationError(file) {
    if (!/\.xlsx$/i.test(file.name)) {
      return "Only .xlsx files are accepted.";
    }
    if (file.size === 0) {
      return "The selected file is empty.";
    }
    if (file.size > maxSize) {
      return "The selected file exceeds the " + formatSize(maxSize) + " limit.";
    }
    return "";
  }

  // ---- File selection ---------------------------------------------------

  function showSuccess(fileName, resultsUrl) {
    successText.textContent = "“" + fileName + "” was uploaded.";
    successLink.href = resultsUrl;
    successLink.setAttribute("aria-label", "View contents of " + fileName);
    successPanel.hidden = false;
  }

  function hideSuccess() {
    successPanel.hidden = true;
  }

  function selectFile(file) {
    currentFile = file || null;
    if (currentFile) {
      hideSuccess();
    }
    if (!currentFile) {
      selectedFile.hidden = true;
      uploadButton.disabled = true;
      return;
    }

    selectedName.textContent = currentFile.name;
    selectedSize.textContent = formatSize(currentFile.size);
    selectedFile.hidden = false;

    var problem = clientValidationError(currentFile);
    uploadButton.disabled = Boolean(problem);
    setStatus(problem ? "error" : null, problem);
  }

  function clearSelection() {
    fileInput.value = "";
    selectFile(null);
  }

  fileInput.addEventListener("change", function () {
    selectFile(fileInput.files[0]);
  });

  clearButton.addEventListener("click", function () {
    clearSelection();
    setStatus(null, "");
  });

  ["dragenter", "dragover"].forEach(function (type) {
    dropzone.addEventListener(type, function (event) {
      event.preventDefault();
      if (!busy) {
        dropzone.classList.add("is-dragover");
      }
    });
  });

  ["dragleave", "drop"].forEach(function (type) {
    dropzone.addEventListener(type, function (event) {
      event.preventDefault();
      dropzone.classList.remove("is-dragover");
    });
  });

  dropzone.addEventListener("drop", function (event) {
    var files = event.dataTransfer && event.dataTransfer.files;
    if (!busy && files && files.length) {
      selectFile(files[0]);
    }
  });

  function jobUrl(template, jobId) {
    return template.replace(JOB_ID_PLACEHOLDER, encodeURIComponent(jobId));
  }

  // ---- Recent imports ---------------------------------------------------
  // The list is rendered by the server from stored imports; new uploads are added
  // here with the same markup. Only file metadata is shown, never cell values.

  var FILE_ICON_PATHS = [
    "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z",
    "M14 3v5h5M9 13l3 4M12 13l-3 4",
  ];
  // Mirrors core.views.RECENT_STATUS_DISPLAY for the statuses a new upload can have.
  var RECENT_STATUS = {
    pending: { label: "Uploaded", className: "uploaded" },
    failed: { label: "Failed", className: "failed" },
  };
  // Analysis errors after which the server marks the import failed
  // (imports.views.JOB_FAILING_ANALYSIS_CODES, plus a missing stored file).
  var FAILING_ANALYSIS_CODES = ["invalid_workbook", "unreadable_content", "file_missing"];
  var timeFormat = new Intl.DateTimeFormat(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

  function svgIcon(paths) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    paths.forEach(function (d) {
      var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    });
    return svg;
  }

  function localizeTime(element) {
    var date = new Date(element.getAttribute("datetime"));
    if (!isNaN(date.getTime())) {
      element.textContent = timeFormat.format(date);
    }
  }

  function addRecent(fileName, statusKey, resultsUrl) {
    var status = RECENT_STATUS[statusKey];
    var item = document.createElement("li");
    item.className = "recent-item";

    var icon = document.createElement("span");
    icon.className = "recent-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.appendChild(svgIcon(FILE_ICON_PATHS));

    var body = document.createElement("div");
    body.className = "recent-body";
    var name = document.createElement("span");
    name.className = "recent-name";
    name.textContent = fileName;
    name.title = fileName;
    var meta = document.createElement("span");
    meta.className = "recent-meta";
    var time = document.createElement("time");
    time.setAttribute("datetime", new Date().toISOString());
    localizeTime(time);
    meta.appendChild(document.createTextNode("Uploaded "));
    meta.appendChild(time);
    body.appendChild(name);
    body.appendChild(meta);

    var pill = document.createElement("span");
    pill.className = "status-pill status-" + status.className;
    pill.textContent = status.label;

    var action = document.createElement("div");
    action.className = "recent-action";
    if (resultsUrl) {
      var link = document.createElement("a");
      link.className = "button button-outline button-small";
      link.href = resultsUrl;
      link.textContent = "View Contents";
      link.setAttribute("aria-label", "View contents of " + fileName);
      action.appendChild(link);
    } else {
      var unavailable = document.createElement("span");
      unavailable.className = "recent-unavailable";
      unavailable.textContent = "Not available";
      action.appendChild(unavailable);
    }

    item.appendChild(icon);
    item.appendChild(body);
    item.appendChild(pill);
    item.appendChild(action);
    recentList.prepend(item);
    while (recentList.children.length > recentLimit) {
      recentList.removeChild(recentList.lastElementChild);
    }
    recentList.hidden = false;
    recentEmpty.hidden = true;
  }

  Array.prototype.forEach.call(recentList.querySelectorAll("time[data-local-time]"), localizeTime);

  // ---- Upload and analyze ----------------------------------------------

  // Checks the stored workbook can be read, so problems are reported right away.
  function analyze(job) {
    setBusy(true, "Checking file…");
    setStatus(null, "File uploaded. Checking that it can be read…");

    return requestJson(jobUrl(analyzeUrlTemplate, job.id), {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    }).then(function (result) {
      // The file is stored either way, so re-uploading means picking it again.
      clearSelection();
      var resultsUrl = jobUrl(resultsUrlTemplate, job.id);
      if (!result.ok || !result.data) {
        var message = errorMessage(result, "The file was uploaded but could not be analyzed.");
        setStatus("error", message);
        var failed = result.data && FAILING_ANALYSIS_CODES.indexOf(result.data.code) !== -1;
        addRecent(job.original_filename, failed ? "failed" : "pending", failed ? null : resultsUrl);
        return;
      }
      setStatus(null, "");
      showSuccess(job.original_filename, resultsUrl);
      addRecent(job.original_filename, "pending", resultsUrl);
    });
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (busy || !currentFile) {
      return;
    }

    var problem = clientValidationError(currentFile);
    if (problem) {
      setStatus("error", problem);
      return;
    }

    var fileName = currentFile.name;
    var body = new FormData();
    body.append("file", currentFile);

    hideSuccess();
    setBusy(true, "Uploading…");
    setStatus(null, "Uploading “" + fileName + "”…");

    requestJson(uploadUrl, {
      method: "POST",
      body: body,
      headers: { "X-CSRFToken": csrfToken(), Accept: "application/json" },
      credentials: "same-origin",
    })
      .then(function (result) {
        if (!result.ok || !result.data) {
          // Rejected uploads are not stored, so they are not listed as imports.
          setStatus("error", errorMessage(result, "The file could not be uploaded. Please try again."));
          return;
        }
        return analyze(result.data);
      })
      .catch(function () {
        setStatus("error", NETWORK_ERROR);
      })
      .finally(function () {
        setBusy(false);
      });
  });
})();
