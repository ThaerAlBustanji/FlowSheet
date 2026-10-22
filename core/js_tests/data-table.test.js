// Run with: node --test core/js_tests/data-table.test.js
const test = require("node:test");
const assert = require("node:assert/strict");

const table = require("../static/core/js/data-table.js");

test("keeps every value under its header, padding short rows", () => {
  const model = table.buildModel(["A", null, "C"], [["a1", "b1", "c1"], ["a2"]]);

  assert.deepEqual(model.rows, [
    ["a1", "b1", "c1"],
    ["a2", null, null],
  ]);
});

test("null headers get a 1-based 'Column N' placeholder, matching the server", () => {
  const model = table.buildModel(["Name", null, "", 42], [["x", 1, 2, 3]]);

  assert.deepEqual(
    model.columns.map((column) => [column.label, column.placeholder]),
    [
      ["Name", "Column 1"],
      [null, "Column 2"],
      [null, "Column 3"],
      ["42", "Column 4"],
    ]
  );
});

test("server-provided column types and sortability override local inference", () => {
  const model = table.buildModel(
    ["Amount", "Notes"],
    [[1, "a"]],
    [{ type: "number", sortable: true }, { type: "mixed", sortable: false }]
  );

  assert.deepEqual(
    model.columns.map((column) => [column.type, column.sortable]),
    [
      ["number", true],
      ["mixed", false],
    ]
  );
});

test("sort state cycles ascending, descending, then unsorted", () => {
  let state = { index: null, direction: null };
  state = table.nextSortState(state, 2);
  assert.deepEqual(state, { index: 2, direction: "asc" });
  state = table.nextSortState(state, 2);
  assert.deepEqual(state, { index: 2, direction: "desc" });
  state = table.nextSortState(state, 2);
  assert.deepEqual(state, { index: null, direction: null });
  assert.deepEqual(table.nextSortState({ index: 1, direction: "desc" }, 0), { index: 0, direction: "asc" });
});

test("column types come from values, not header names", () => {
  const rows = [
    [3, "2026-01-05T00:00:00", "beta", true, 1, null],
    [1, "2026-01-01T00:00:00", "Alpha", false, "N/A", null],
    [null, "2025-12-31", "2026-02-01", true, 2, null],
  ];
  const model = table.buildModel(["Date", "Amount", "Name", "Flag", "Mixed", "Blank"], rows);

  assert.deepEqual(
    model.columns.map((column) => [column.type, column.sortable]),
    [
      ["number", true],
      ["date", true],
      ["text", true],
      ["boolean", true],
      ["mixed", false],
      ["empty", false],
    ]
  );
});

test("numbers sort numerically and dates chronologically, with empties last", () => {
  const rows = [[10, "2026-03-01"], [null, null], [9, "2025-12-31T23:00:00"], [100, "2026-01-15"]];

  assert.deepEqual(
    table.sortRows(rows, 0, "number", "asc").map((row) => row[0]),
    [9, 10, 100, null]
  );
  assert.deepEqual(
    table.sortRows(rows, 0, "number", "desc").map((row) => row[0]),
    [100, 10, 9, null]
  );
  assert.deepEqual(
    table.sortRows(rows, 1, "date", "asc").map((row) => row[1]),
    ["2025-12-31T23:00:00", "2026-01-15", "2026-03-01", null]
  );
});

test("text sorts case-insensitively and naturally, and keeps ties stable", () => {
  const rows = [["item 10", 1], ["Item 2", 2], ["apple", 3], ["item 2", 4]];

  assert.deepEqual(
    table.sortRows(rows, 0, "text", "asc").map((row) => row[1]),
    [3, 2, 4, 1]
  );
});

test("sorting does not modify the original rows", () => {
  const rows = [[2], [1]];
  table.sortRows(rows, 0, "number", "asc");

  assert.deepEqual(rows, [[2], [1]]);
});

test("values are displayed as returned, and blanks become placeholders", () => {
  assert.equal(table.displayText(1.5), "1.5");
  assert.equal(table.displayText(0), "0");
  assert.equal(table.displayText(false), "false");
  assert.equal(table.displayText("2026-01-01T00:00:00"), "2026-01-01T00:00:00");
  assert.equal(table.displayText(null), null);
  assert.equal(table.displayText("   "), null);
});

test("a single row or no rows is not sortable", () => {
  assert.equal(table.buildModel(["A"], [[1]]).columns[0].sortable, false);
  assert.equal(table.buildModel(["A"], []).columns[0].sortable, false);
});

test("server columns can carry a header note and an unmapped flag", () => {
  const model = table.buildModel(
    ["Identifier", "Category"],
    [["A-1", null]],
    [
      { type: "text", sortable: true, note: "From A", kind: "template", source_column: 0 },
      { type: "empty", sortable: false, note: "Not mapped", kind: "template", source_column: null },
    ]
  );

  assert.deepEqual(
    model.columns.map((column) => [column.note, column.unmapped]),
    [
      ["From A", false],
      ["Not mapped", true],
    ]
  );
});
