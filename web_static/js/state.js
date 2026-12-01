/* VocApp Web — shared client state (single source of truth). */
"use strict";

export const state = {
  categories: [],
  search: "",
  category: "",
  sort: "id",
  order: "asc",
  limit: 100,
  offset: 0,
  shown: 0,
  editingId: null,
  breakdownWordId: null,
  /* True while the backend serves the read-only SQLite fallback
     (home server offline): writes are blocked and the banner shows. */
  readOnly: false,
};
