(function () {
  "use strict";

  var SEARCH_DELAY_MS = 300;

  var root = document.getElementById("results");
  if (!root) {
    return;
  }

  var api = window.FlowSheetApi;
  var dataTable = window.FlowSheetDataTable;
  var rowsUrl = root.dataset.rowsUrl;

  var searchInput = document.getElementById("results-search");
  var summary = document.getElementById("results-summary");
  var tableWrap = document.getElementById("results-table");
  var errorBox = document.getElementById("results-error");
  var errorMessage = document.getElementById("results-error-message");
  var retryButton = document.getElementById("results-retry");
  var backLink = document.getElementById("results-back");
  var pagination = document.getElementById("pagination");
  var prevButton = document.getElementById("page-prev");
  var nextButton = document.getElementById("page-next");
  var pageInfo = document.getElementById("page-info");
  var statWorksheet = document.getElementById("stat-worksheet");
  var statColumns = document.getElementById("stat-columns");
  var statRows = document.getElementById("stat-rows");
  // Present only on the standardized-data page.
  var statIssues = document.getElementById("stat-issues");
  var issuesToggle = document.getElementById("issues-only");
  var issueSummary = document.getElementById("issue-summary");
  var issueSummaryList = document.getElementById("issue-summary-list");

  // Current request state; mirrored in the address bar so reloads keep the view.
  var state = readStateFromUrl();
  var lastData = null;
  var controller = null;
  var searchTimer = null;
  var focusColumnAfterLoad = null;

  // ---- State and URLs ---------------------------------------------------

  function readStateFromUrl() {
    var params = new URLSearchParams(window.location.search);
    var page = parseInt(params.get("page"), 10);
    var sort = parseInt(params.get("sort"), 10);
    return {
      page: page > 0 ? page : 1,
      q: (params.get("q") || "").trim(),
      sort: sort >= 0 ? sort : null,
      dir: params.get("dir") === "desc" ? "desc" : "asc",
      issues: params.get("issues") === "1",
    };
  }

  function queryString() {
    var params = new URLSearchParams();
    if (state.page > 1) {
      params.set("page", String(state.page));
    }
    if (state.q) {
      params.set("q", state.q);
    }
    if (state.sort !== null) {
      params.set("sort", String(state.sort));
      params.set("dir", state.dir);
    }
    if (state.issues) {
      params.set("issues", "1");
    }
    return params.toString();
  }

  function syncAddressBar() {
    var qs = queryString();
    window.history.replaceState(null, "", qs ? "?" + qs : window.location.pathname);
  }

  // ---- Helpers ------------------------------------------------------------

  function formatCount(value) {
    return Number(value).toLocaleString();
  }

  function setLoading(isLoading) {
    root.classList.toggle("is-loading", isLoading);
    tableWrap.setAttribute("aria-busy", isLoading ? "true" : "false");
    prevButton.disabled = isLoading || !lastData || lastData.page <= 1;
    nextButton.disabled = isLoading || !lastData || lastData.page >= lastData.num_pages;
    if (isLoading) {
      summary.textContent = "Loading rows…";
    }
  }

  // Retrying only helps for network problems, server errors and rate limiting;
  // other errors (e.g. a missing or unreadable workbook) offer a way back instead.
  function isRetryable(status) {
    return !status || status >= 500 || status === 429;
  }

  function showError(message, canRetry) {
    errorMessage.textContent = message || "The rows could not be loaded.";
    retryButton.hidden = !canRetry;
    backLink.hidden = Boolean(canRetry);
    errorBox.hidden = false;
    summary.textContent = "";
    if (!lastData) {
      tableWrap.hidden = true;
    }
  }

  function describeRange(data) {
    if (data.matching_rows === 0) {
      return data.query ? "No rows match your search." : "No data rows.";
    }
    var first = (data.page - 1) * data.page_size + 1;
    var last = first + data.rows.length - 1;
    var range = formatCount(first) + "–" + formatCount(last) + " of " + formatCount(data.matching_rows);
    if (data.query) {
      return "Showing " + range + " matching rows (" + formatCount(data.total_rows) + " total)";
    }
    return "Showing " + range + " rows";
  }

  // ---- Rendering ----------------------------------------------------------

  function showData(data) {
    lastData = data;
    state.page = data.page;
    errorBox.hidden = true;
    tableWrap.hidden = false;

    if (statWorksheet) {
      statWorksheet.textContent = data.worksheet;
    }
    if (statColumns) {
      statColumns.textContent = formatCount(data.columns.length);
    }
    if (statRows) {
      statRows.textContent = formatCount(data.total_rows);
    }
    showIssueSummary(data);

    var cellIssues = {};
    (data.issues || []).forEach(function (issue) {
      cellIssues[issue.row + ":" + issue.column] = issue;
    });

    var emptyMessage = "This worksheet has column headers but no data rows below them.";
    if (data.query) {
      emptyMessage = "No rows match “" + data.query + "”. Try a different search.";
    } else if (data.only_issues) {
      emptyMessage = "No rows have conversion issues.";
    }

    dataTable.render(tableWrap, {
      columns: data.columns,
      rows: data.rows,
      rowNumbers: data.row_numbers,
      cellIssues: cellIssues,
      sort: { index: data.sort, direction: data.dir },
      onSort: changeSort,
      emptyMessage: emptyMessage,
    });

    summary.textContent = describeRange(data);
    pageInfo.textContent = "Page " + formatCount(data.page) + " of " + formatCount(data.num_pages);
    pagination.hidden = data.num_pages <= 1;

    if (focusColumnAfterLoad !== null) {
      var button = tableWrap.querySelector(
        'th[data-column-index="' + focusColumnAfterLoad + '"] button'
      );
      if (button) {
        button.focus();
      }
      focusColumnAfterLoad = null;
    }
  }

  function showIssueSummary(data) {
    if (statIssues && data.issue_total !== undefined) {
      statIssues.textContent = formatCount(data.issue_total);
    }
    if (!issueSummary || data.issue_total === undefined) {
      return;
    }
    issueSummary.hidden = data.issue_total === 0;
    issueSummaryList.replaceChildren();
    (data.issue_summary || []).forEach(function (item) {
      var li = document.createElement("li");
      var field = document.createElement("strong");
      field.textContent = item.label;
      li.appendChild(field);
      li.appendChild(document.createTextNode(
        ": " + formatCount(item.count) + " value" + (item.count === 1 ? "" : "s") + " not converted (" +
          item.code.replace(/_/g, " ") + ")"
      ));
      issueSummaryList.appendChild(li);
    });
  }

  // ---- Loading ------------------------------------------------------------

  function load() {
    if (controller) {
      controller.abort();
    }
    var current = new AbortController();
    controller = current;
    syncAddressBar();
    setLoading(true);

    var qs = queryString();
    api
      .requestJson(rowsUrl + (qs ? "?" + qs : ""), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
        signal: current.signal,
      })
      .then(function (result) {
        if (current !== controller) {
          return;
        }
        if (result.ok && result.data) {
          showData(result.data);
          return;
        }
        // A stale address (for example a bookmarked page that no longer exists): start over.
        var code = result.data && result.data.code;
        if (result.status === 400 && (code === "invalid_page" || code === "invalid_sort")) {
          if (state.page !== 1 || state.sort !== null) {
            state.page = 1;
            if (code === "invalid_sort") {
              state.sort = null;
            }
            load();
            return;
          }
        }
        showError(
          api.errorMessage(result, "The rows could not be loaded. Please try again."),
          isRetryable(result.status)
        );
      })
      .catch(function (error) {
        if (current === controller && error.name !== "AbortError") {
          showError(api.NETWORK_ERROR, true);
        }
      })
      .finally(function () {
        if (current === controller) {
          controller = null;
          setLoading(false);
        }
      });
  }

  // ---- Events -------------------------------------------------------------

  function changeSort(columnIndex) {
    var next = dataTable.nextSortState({ index: state.sort, direction: state.dir }, columnIndex);
    state.sort = next.index;
    state.dir = next.direction || "asc";
    state.page = 1;
    focusColumnAfterLoad = columnIndex;
    load();
  }

  function applySearch() {
    window.clearTimeout(searchTimer);
    var query = searchInput.value.trim();
    if (query === state.q) {
      return;
    }
    state.q = query;
    state.page = 1;
    load();
  }

  searchInput.value = state.q;
  searchInput.addEventListener("input", function () {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(applySearch, SEARCH_DELAY_MS);
  });
  searchInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") {
      event.preventDefault();
      applySearch();
    }
  });

  prevButton.addEventListener("click", function () {
    if (lastData && state.page > 1) {
      state.page -= 1;
      load();
    }
  });

  nextButton.addEventListener("click", function () {
    if (lastData && state.page < lastData.num_pages) {
      state.page += 1;
      load();
    }
  });

  retryButton.addEventListener("click", load);

  if (issuesToggle) {
    issuesToggle.checked = state.issues;
    issuesToggle.addEventListener("change", function () {
      state.issues = issuesToggle.checked;
      state.page = 1;
      load();
    });
  }

  // Show the upload time in the viewer's own time zone.
  Array.prototype.forEach.call(document.querySelectorAll("time[data-local-time]"), function (element) {
    var date = new Date(element.getAttribute("datetime"));
    if (!isNaN(date.getTime())) {
      element.textContent = date.toLocaleString(undefined, {
        day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
      });
    }
  });

  load();
})();
