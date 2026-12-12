/* Progressive enhancement for TeamMemBench sortable leaderboard & family filter.
 * Uses Baseline Invoker Commands with feature-detected click fallback,
 * moves existing <tr> DOM nodes (preserving focus/state), and announces sort state via role="status".
 */

(() => {
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

  function initSortableTable(table) {
    const tbody = table.tBodies[0];
    if (!tbody) return;
    const statusId = table.dataset.statusId;
    const statusEl = statusId ? document.getElementById(statusId) : null;

    function getCellValue(row, colIndex) {
      const cell = row.cells[colIndex];
      if (!cell) return "";
      return cell.dataset.value !== undefined ? cell.dataset.value : cell.textContent.trim();
    }

    function sortBy(button) {
      const th = button.closest("th");
      if (!th) return;
      const colIndex = th.cellIndex;
      const type = th.dataset.type || "text";
      const defaultDir = th.dataset.defaultDir || "ascending";
      const current = th.getAttribute("aria-sort");
      const direction = current
        ? current === "ascending"
          ? "descending"
          : "ascending"
        : defaultDir;

      for (const header of table.tHead.rows[0].cells) {
        header.removeAttribute("aria-sort");
      }
      th.setAttribute("aria-sort", direction);

      const factor = direction === "ascending" ? 1 : -1;
      const rows = Array.from(tbody.rows);
      rows.sort((a, b) => {
        const va = getCellValue(a, colIndex);
        const vb = getCellValue(b, colIndex);
        if (type === "number") {
          const na = Number(va);
          const nb = Number(vb);
          if (Number.isNaN(na) && Number.isNaN(nb)) return 0;
          if (Number.isNaN(na)) return 1;
          if (Number.isNaN(nb)) return -1;
          return factor * (na - nb);
        }
        return factor * collator.compare(va, vb);
      });

      const reorder = () => {
        for (const row of rows) {
          if (typeof tbody.moveBefore === "function") {
            tbody.moveBefore(row, null);
          } else {
            tbody.appendChild(row);
          }
        }
      };

      reorder();

      if (statusEl) {
        const label = button.textContent.replace(/[▲▼↕]/g, "").trim();
        statusEl.textContent = `Sorted by ${label}, ${direction}, ${rows.length} rows.`;
      }
    }

    table.addEventListener("command", (event) => {
      if (event.command === "--sort" && event.source) {
        sortBy(event.source);
      }
    });

    if (!("commandForElement" in HTMLButtonElement.prototype)) {
      for (const btn of table.tHead.querySelectorAll('button[command="--sort"]')) {
        btn.addEventListener("click", () => sortBy(btn));
      }
    }
  }

  function initFamilyFilters() {
    const bar = document.querySelector("[data-family-filter]");
    const table = document.getElementById("leaderboard-table");
    if (!bar || !table || !table.tBodies[0]) return;
    const buttons = Array.from(bar.querySelectorAll("button[data-family]"));
    const rows = Array.from(table.tBodies[0].rows);
    const statusEl = document.getElementById("leaderboard-status");

    for (const btn of buttons) {
      btn.addEventListener("click", () => {
        const fam = btn.dataset.family;
        for (const b of buttons) b.setAttribute("aria-pressed", String(b === btn));
        let shown = 0;
        for (const row of rows) {
          const match = fam === "all" || row.dataset.family === fam;
          row.hidden = !match;
          if (match) shown += 1;
        }
        if (statusEl) {
          statusEl.textContent = `Showing ${shown} of ${rows.length} memory systems.`;
        }
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    for (const t of document.querySelectorAll("table[data-sortable]")) {
      initSortableTable(t);
    }
    initFamilyFilters();
  });
})();
