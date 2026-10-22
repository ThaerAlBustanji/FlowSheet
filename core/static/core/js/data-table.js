/*
 * FlowSheet data table: renders any headers + rows returned by the FlowSheet API.
 *
 * Local mode (dashboard preview), sorting the given rows in the browser:
 *   FlowSheetDataTable.render(container, { headers: [...], rows: [[...]] })
 *
 * Server mode (results page), where the server has already sorted the page:
 *   FlowSheetDataTable.render(container, {
 *     columns: [{header, type, sortable}, ...], rows: [[...]], rowNumbers: [...],
 *     sort: {index, direction}, onSort: function (columnIndex) {...},
 *   })
 *
 * Column types are inferred from the values themselves (never from header names),
 * and a column is only sortable when all of its non-empty values share one type.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.FlowSheetDataTable = api;
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // Formats produced by the analysis service for Excel dates and times.
  var ISO_DATE = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$/;
  var ISO_TIME = /^\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/;
  var STRING_KINDS = { text: true, date: true, time: true };
  var SORTABLE_TYPES = { number: true, boolean: true, date: true, time: true, text: true };
  var TOOLTIP_MIN_LENGTH = 24;

  var collator =
    typeof Intl !== "undefined"
      ? new Intl.Collator(undefined, { numeric: true, sensitivity: "base" })
      : null;

  // ---- Pure helpers (no DOM) ------------------------------------------

  function isEmpty(value) {
    return value === null || value === undefined || (typeof value === "string" && value.trim() === "");
  }

  // 0 -> "A", 25 -> "Z", 26 -> "AA", matching Excel column letters.
  function columnLetter(index) {
    var n = index + 1;
    var letters = "";
    while (n > 0) {
      var remainder = (n - 1) % 26;
      letters = String.fromCharCode(65 + remainder) + letters;
      n = Math.floor((n - 1) / 26);
    }
    return letters;
  }

  function valueKind(value) {
    if (typeof value === "number") {
      return "number";
    }
    if (typeof value === "boolean") {
      return "boolean";
    }
    if (typeof value === "string") {
      if (ISO_DATE.test(value)) {
        return "date";
      }
      if (ISO_TIME.test(value)) {
        return "time";
      }
      return "text";
    }
    return "other";
  }

  // Returns "number", "boolean", "date", "time", "text", "mixed" or "empty".
  function columnType(rows, index) {
    var type = null;
    for (var i = 0; i < rows.length; i++) {
      var value = rows[i][index];
      if (isEmpty(value)) {
        continue;
      }
      var kind = valueKind(value);
      if (type === null) {
        type = kind;
      } else if (kind !== type) {
        // Mixing text with dates/times is still text; any other mix is unsafe to sort.
        if (STRING_KINDS[kind] && STRING_KINDS[type]) {
          type = "text";
        } else {
          return "mixed";
        }
      }
    }
    if (type === "other") {
      return "mixed";
    }
    return type || "empty";
  }

  // `columnInfo` (optional) supplies server-computed {type, sortable} per column.
  function buildModel(headers, rows, columnInfo) {
    var columns = headers.map(function (header, index) {
      return {
        index: index,
        label: isEmpty(header) ? null : String(header),
        placeholder: "Column " + (index + 1),
        type: null,
        sortable: false,
      };
    });

    // Pad or trim each row so every value stays under its own header.
    var normalizedRows = rows.map(function (row) {
      return columns.map(function (column) {
        return column.index < row.length ? row[column.index] : null;
      });
    });

    columns.forEach(function (column) {
      var info = columnInfo && columnInfo[column.index];
      if (info) {
        column.type = info.type;
        column.sortable = Boolean(info.sortable);
        column.note = info.note || "";
        column.unmapped = info.kind === "template" && info.source_column === null;
      } else {
        column.type = columnType(normalizedRows, column.index);
        column.sortable = Boolean(SORTABLE_TYPES[column.type]) && normalizedRows.length > 1;
      }
    });

    return { columns: columns, rows: normalizedRows };
  }

  // Unsorted -> ascending -> descending -> unsorted.
  function nextSortState(current, index) {
    if (!current || current.index !== index) {
      return { index: index, direction: "asc" };
    }
    if (current.direction === "asc") {
      return { index: index, direction: "desc" };
    }
    return { index: null, direction: null };
  }

  function compareValues(a, b, type) {
    if (type === "number") {
      return a - b;
    }
    if (type === "boolean") {
      return a === b ? 0 : a ? 1 : -1;
    }
    if (type === "date" || type === "time") {
      // ISO strings sort chronologically when compared as plain strings.
      return a < b ? -1 : a > b ? 1 : 0;
    }
    return collator ? collator.compare(a, b) : String(a).localeCompare(String(b));
  }

  // Positions of `rows` in sorted order. Stable; empty cells always go last.
  function sortedOrder(rows, columnIndex, type, direction) {
    var factor = direction === "desc" ? -1 : 1;
    return rows
      .map(function (row, position) {
        return position;
      })
      .sort(function (x, y) {
        var a = rows[x][columnIndex];
        var b = rows[y][columnIndex];
        var aEmpty = isEmpty(a);
        var bEmpty = isEmpty(b);
        if (aEmpty || bEmpty) {
          return aEmpty === bEmpty ? x - y : aEmpty ? 1 : -1;
        }
        return compareValues(a, b, type) * factor || x - y;
      });
  }

  function sortRows(rows, columnIndex, type, direction) {
    return sortedOrder(rows, columnIndex, type, direction).map(function (position) {
      return rows[position];
    });
  }

  function displayText(value) {
    return isEmpty(value) ? null : String(value);
  }

  // ---- DOM rendering ---------------------------------------------------

  function textSpan(text, className) {
    var span = document.createElement("span");
    span.className = className;
    span.textContent = text;
    if (text.length >= TOOLTIP_MIN_LENGTH) {
      span.title = text;
    }
    return span;
  }

  function emptyMarker(label) {
    var wrapper = document.createElement("span");
    wrapper.className = "cell-empty";
    var dash = document.createElement("span");
    dash.setAttribute("aria-hidden", "true");
    dash.textContent = "—";
    var hidden = document.createElement("span");
    hidden.className = "visually-hidden";
    hidden.textContent = label;
    wrapper.appendChild(dash);
    wrapper.appendChild(hidden);
    return wrapper;
  }

  function headerContent(column) {
    var text = column.label === null ? column.placeholder : column.label;
    var label = textSpan(text, column.label === null ? "cell-text is-placeholder" : "cell-text");
    if (!column.note) {
      return label;
    }
    var wrapper = document.createElement("span");
    wrapper.className = "header-with-note";
    wrapper.appendChild(label);
    wrapper.appendChild(textSpan(column.note, "header-note"));
    return wrapper;
  }

  // A value that could not be converted: shown as its original value, flagged.
  function issueMarker(issue) {
    var original = displayText(issue.value);
    var wrapper = document.createElement("span");
    wrapper.className = "cell-issue";
    wrapper.title = issue.message + " Original value: " + (original === null ? "(blank)" : original);
    var hidden = document.createElement("span");
    hidden.className = "visually-hidden";
    hidden.textContent = "Not converted: ";
    wrapper.appendChild(hidden);
    wrapper.appendChild(document.createTextNode(original === null ? "(blank)" : original));
    return wrapper;
  }

  function render(container, options) {
    var serverColumns = options.columns || null;
    var headers = serverColumns
      ? serverColumns.map(function (column) {
          return column.header;
        })
      : options.headers || [];
    var model = buildModel(headers, options.rows || [], serverColumns);
    var emptyMessage = options.emptyMessage || "There are no data rows to show.";
    var rowNumbers = options.rowNumbers || null;
    // Optional {"<row position>:<column index>": {message, value}} from the server.
    var cellIssues = options.cellIssues || {};
    // With onSort, the caller fetches sorted data; otherwise sort locally.
    var onSort = typeof options.onSort === "function" ? options.onSort : null;
    var sort = options.sort || { index: null, direction: null };

    var table = document.createElement("table");
    table.className = "data-table";
    var thead = document.createElement("thead");
    var tbody = document.createElement("tbody");
    table.appendChild(thead);
    table.appendChild(tbody);

    var headerRow = document.createElement("tr");
    if (rowNumbers) {
      var rowHeader = document.createElement("th");
      rowHeader.scope = "col";
      rowHeader.className = "row-number";
      rowHeader.textContent = "Row";
      headerRow.appendChild(rowHeader);
    }
    var headerCells = model.columns.map(function (column) {
      var th = document.createElement("th");
      th.scope = "col";
      th.dataset.columnIndex = String(column.index);
      if (column.type === "number") {
        th.classList.add("is-number");
      }
      if (column.unmapped) {
        th.classList.add("is-unmapped");
      }

      if (!column.sortable) {
        th.appendChild(headerContent(column));
        headerRow.appendChild(th);
        return th;
      }

      th.setAttribute("aria-sort", "none");
      var button = document.createElement("button");
      button.type = "button";
      button.className = "sort-button";
      button.appendChild(headerContent(column));
      var indicator = document.createElement("span");
      indicator.className = "sort-indicator";
      indicator.setAttribute("aria-hidden", "true");
      button.appendChild(indicator);
      button.addEventListener("click", function () {
        cycleSort(column.index);
      });
      th.appendChild(button);
      headerRow.appendChild(th);
      return th;
    });
    thead.appendChild(headerRow);

    function cycleSort(index) {
      if (onSort) {
        onSort(index);
        return;
      }
      sort = nextSortState(sort, index);
      renderBody();
    }

    function renderBody() {
      headerCells.forEach(function (th, index) {
        if (!model.columns[index].sortable) {
          return;
        }
        var state = sort.index === index ? sort.direction : null;
        th.setAttribute(
          "aria-sort",
          state === "asc" ? "ascending" : state === "desc" ? "descending" : "none"
        );
      });

      var order =
        onSort || sort.index === null || !model.columns[sort.index]
          ? model.rows.map(function (row, position) {
              return position;
            })
          : sortedOrder(model.rows, sort.index, model.columns[sort.index].type, sort.direction);

      tbody.replaceChildren();
      if (order.length === 0) {
        var emptyRow = document.createElement("tr");
        var emptyCell = document.createElement("td");
        emptyCell.className = "table-empty";
        emptyCell.colSpan = Math.max(model.columns.length + (rowNumbers ? 1 : 0), 1);
        emptyCell.textContent = emptyMessage;
        emptyRow.appendChild(emptyCell);
        tbody.appendChild(emptyRow);
        return;
      }

      order.forEach(function (position) {
        var tr = document.createElement("tr");
        if (rowNumbers) {
          var numberCell = document.createElement("td");
          numberCell.className = "row-number";
          numberCell.textContent = String(rowNumbers[position]);
          tr.appendChild(numberCell);
        }
        model.rows[position].forEach(function (value, index) {
          var td = document.createElement("td");
          var text = displayText(value);
          var issue = cellIssues[position + ":" + index];
          if (issue) {
            td.classList.add("has-issue");
            td.appendChild(issueMarker(issue));
          } else if (text === null) {
            td.appendChild(emptyMarker("Empty"));
          } else {
            td.appendChild(textSpan(text, "cell-text"));
          }
          if (model.columns[index].type === "number") {
            td.classList.add("is-number");
          }
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
    }

    renderBody();
    container.replaceChildren(table);

    return {
      hasSortableColumns: model.columns.some(function (column) {
        return column.sortable;
      }),
    };
  }

  return {
    render: render,
    buildModel: buildModel,
    nextSortState: nextSortState,
    columnType: columnType,
    columnLetter: columnLetter,
    sortRows: sortRows,
    displayText: displayText,
  };
});
