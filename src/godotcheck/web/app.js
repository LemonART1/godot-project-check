import { api, createI18n, el, toast } from "./ui.js";
import { STRINGS } from "./strings.js";

const i18n = await createI18n(STRINGS);
const { t } = i18n;
const fmt = (n) => new Intl.NumberFormat(i18n.lang === "ru" ? "ru-RU" : "en-US").format(Math.round(n));

function fmtBytes(bytes) {
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes ?? 0;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const locale = i18n.lang === "ru" ? "ru-RU" : "en-US";
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: unit ? 1 : 0 }).format(value);
  return `${number} ${units[unit]}`;
}

let viewData = null;
let kindFilter = "all";
let severityFilter = "all";
let searchText = "";
let pollTimer = null;

function errorText(error) {
  const code = String(error?.message ?? "");
  const text = t(code);
  return text === code ? t("job_failed") : text;
}

async function refresh() {
  viewData = await api("view", {});
  render();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (viewData?.job && !viewData.job.done) {
    pollTimer = setTimeout(() => refresh().catch(() => {}), 250);
  }
}

async function openProject(path) {
  try {
    if (path) {
      await api("open_path", { path, settings: collectSettings() });
    } else {
      await api("pick_project", { title: t("pick_title"), settings: collectSettings() });
    }
    await refresh();
  } catch (error) {
    toast(errorText(error), true);
  }
}

function collectSettings() {
  return {
    skip_addons: document.querySelector("#skip-addons")?.checked ?? viewData?.settings?.skip_addons ?? true,
    max_image_side: Number(document.querySelector("#max-side")?.value ?? viewData?.settings?.max_image_side ?? 2048),
    wav_max_seconds: Number(document.querySelector("#wav-max")?.value ?? viewData?.settings?.wav_max_seconds ?? 30),
  };
}

async function rescan() {
  try {
    await api("rescan", { settings: collectSettings() });
    await refresh();
  } catch (error) {
    toast(errorText(error), true);
  }
}

async function saveReport() {
  const format = document.querySelector("#report-format")?.value ?? "md";
  const picked = await api("pick_folder", { title: t("save_report") }).catch((e) => {
    toast(errorText(e), true);
    return null;
  });
  if (!picked?.path) return;
  try {
    const result = await api("save_report", { path: picked.path, format, lang: i18n.lang });
    toast(t("report_saved", { file: result.file }));
  } catch (error) {
    toast(errorText(error), true);
  }
}

function renderSidebar() {
  const recent = viewData?.recent ?? [];
  const rows = recent.length
    ? recent.map((entry) => el("div", { class: "recent-row" },
        el("button", {
          class: "nav" + (viewData.project?.path === entry.path ? " on" : ""),
          title: entry.path,
          onclick: () => openProject(entry.path),
        }, entry.label),
        el("button", {
          class: "btn ghost forget",
          title: t("remove_recent_title"),
          onclick: async () => {
            await api("remove_recent", { path: entry.path });
            await refresh();
          },
        }, "x")))
    : [el("p", { class: "hint" }, t("no_recent"))];
  return el("aside", { class: "side" },
    el("div", { class: "brand" }, el("i", {}, "G"), t("app_title")),
    el("button", { class: "btn primary", onclick: () => openProject(null) }, t("open_project")),
    el("div", { class: "side-title" }, t("recent")),
    el("div", { class: "side-list" }, rows),
    i18n.switcher(async () => { await refresh(); }),
    el("div", { class: "promo" },
      el("small", {}, t("promo_title")),
      el("a", { href: "https://modvault.space", target: "_blank", rel: "noopener" },
        el("b", {}, "ModVault"), el("span", {}, t("promo_modvault"))),
      el("a", { href: "https://vault3d.app", target: "_blank", rel: "noopener" },
        el("b", {}, "Vault 3D"), el("span", {}, t("promo_vault")))));
}

function filteredFindings() {
  const findings = viewData?.result?.findings ?? [];
  const needle = searchText.trim().toLowerCase();
  return findings.filter((finding) => {
    if (kindFilter !== "all" && finding.kind !== kindFilter) return false;
    if (severityFilter !== "all" && finding.severity !== severityFilter) return false;
    if (!needle) return true;
    const haystack = `${finding.code} ${finding.file} ${t(finding.code, finding.params)}`.toLowerCase();
    return haystack.includes(needle);
  });
}

function severityBadge(severity) {
  const label = severity === "error" ? t("sev_error") : severity === "warning" ? t("sev_warning") : t("sev_hint");
  const cls = severity === "error" ? "badge bad" : severity === "warning" ? "badge warn" : "badge";
  return el("span", { class: cls }, label);
}

function findingsTable() {
  const all = viewData.result?.findings ?? [];
  const shown = filteredFindings();
  const rows = shown.slice(0, 400).map((finding) => el("tr", {},
    el("td", {}, severityBadge(finding.severity)),
    el("td", { class: "finding-file" }, finding.code),
    el("td", { class: "finding-file" }, finding.file),
    el("td", { class: "num" }, finding.line ? String(finding.line) : ""),
    el("td", {}, t(finding.code, finding.params)),
    el("td", {},
      el("div", { class: "row-actions" },
        el("button", {
          class: "btn ghost",
          onclick: async () => {
            try {
              await navigator.clipboard.writeText(finding.file);
              toast(t("copied"));
            } catch {
              toast(t("job_failed"), true);
            }
          },
        }, t("copy_path")),
        el("button", {
          class: "btn ghost",
          onclick: async () => {
            try {
              await api("show_in_folder", { file: finding.file });
            } catch (error) { toast(errorText(error), true); }
          },
        }, t("show_folder"))))));
  const header = el("tr", {},
    el("th", {}, t("col_severity")),
    el("th", {}, t("col_check")),
    el("th", {}, t("col_file")),
    el("th", { class: "num" }, t("col_line")),
    el("th", {}, t("col_what")),
    el("th", {}, ""));
  return el("section", { class: "card" },
    el("h2", {}, `${t("filters_title")} (${all.length})`),
    el("p", { class: "hint" }, t("shown_note", { shown: Math.min(shown.length, 400), total: all.length })),
    shown.length
      ? el("table", { class: "table findings-table" }, el("thead", {}, header), el("tbody", {}, rows))
      : el("p", {}, t("no_results")));
}

function filtersCard() {
  const kinds = ["all", "links", "unused", "heavy", "duplicates", "orphans", "portability", "other"];
  const kindOptions = kinds.map((kind) =>
    el("option", { value: kind, selected: kindFilter === kind || null }, t(`kind_${kind}`)));
  const sevOptions = ["all", "error", "warning", "hint"].map((sev) =>
    el("option", { value: sev, selected: severityFilter === sev || null }, t(sev === "all" ? "severity_all" : `sev_${sev}`)));
  return el("section", { class: "card" },
    el("div", { class: "filters-row" },
      el("label", { class: "field" },
        el("span", {}, t("col_check")),
        el("select", {
          onchange: (e) => { kindFilter = e.target.value; render(); },
        }, kindOptions)),
      el("label", { class: "field" },
        el("span", {}, t("col_severity")),
        el("select", {
          onchange: (e) => { severityFilter = e.target.value; render(); },
        }, sevOptions)),
      el("label", { class: "field grow" },
        el("span", {}, t("search_ph")),
        el("input", {
          type: "search", placeholder: t("search_ph"), value: searchText,
          oninput: (e) => { searchText = e.target.value; render(); },
        }))));
}

function settingsCard() {
  const settings = viewData.settings ?? {};
  return el("section", { class: "card" },
    el("h2", {}, t("settings_title")),
    el("div", { class: "settings-grid" },
      el("label", { class: "field check" },
        el("input", { type: "checkbox", id: "skip-addons", checked: settings.skip_addons !== false || null }),
        t("skip_addons")),
      el("label", { class: "field" },
        el("span", {}, t("max_image_side")),
        el("input", { type: "number", id: "max-side", min: "64", max: "16384", value: String(settings.max_image_side ?? 2048) })),
      el("label", { class: "field" },
        el("span", {}, t("wav_max")),
        el("input", { type: "number", id: "wav-max", min: "1", max: "600", value: String(settings.wav_max_seconds ?? 30) }))),
    el("button", { class: "btn", onclick: rescan }, t("rescan")));
}

function summaryCards() {
  const result = viewData.result;
  const byType = result?.by_type ?? {};
  const typeRows = Object.entries(byType)
    .sort((a, b) => b[1].bytes - a[1].bytes)
    .map(([name, info]) => el("li", {}, `${name}: ${fmtBytes(info.bytes)} (${fmt(info.count)})`));
  const topRows = (result?.top_files ?? []).slice(0, 8).map((entry) =>
    el("li", {}, `${entry.file}: ${fmtBytes(entry.size)}`));
  if (!typeRows.length && !topRows.length) return "";
  return el("div", { class: "two-cols" },
    el("section", { class: "card" },
      el("h2", {}, t("by_type_title")),
      el("ul", { class: "small-list" }, typeRows)),
    el("section", { class: "card" },
      el("h2", {}, t("top_files_title")),
      el("ul", { class: "small-list" }, topRows)));
}

function render() {
  document.title = t("app_title");
  const stats = viewData?.result?.stats ?? { errors: 0, warnings: 0, hints: 0, files_checked: 0, total_bytes: 0 };
  const head = el("header", { class: "head" },
    el("div", {},
      el("h1", {}, t("app_title")),
      el("p", {}, viewData?.project ? viewData.project.path : t("no_project_title"))),
    el("div", { class: "row" },
      el("button", { class: "btn", onclick: () => openProject(null) }, t("open_project"))));
  const statRow = el("div", { class: "stats" },
    el("div", { class: "stat" }, el("b", { style: "color:var(--error)" }, fmt(stats.errors)), el("span", {}, t("stat_errors"))),
    el("div", { class: "stat" }, el("b", { style: "color:var(--accent)" }, fmt(stats.warnings)), el("span", {}, t("stat_warnings"))),
    el("div", { class: "stat" }, el("b", {}, fmt(stats.hints)), el("span", {}, t("stat_hints"))),
    el("div", { class: "stat" }, el("b", {}, fmt(stats.files_checked)), el("span", {}, t("stat_files"))),
    el("div", { class: "stat" }, el("b", {}, fmtBytes(stats.total_bytes)), el("span", {}, t("stat_size"))));
  let body;
  if (!viewData) {
    body = el("div", { class: "empty" }, el("b", {}, t("empty_title")), el("p", {}, t("empty_text")));
  } else if (!viewData.project && !(viewData.job && !viewData.job.done)) {
    body = el("div", { class: "empty" },
      el("b", {}, t("empty_title")),
      el("p", {}, t("empty_text")),
      el("button", { class: "btn primary big", onclick: () => openProject(null) }, t("empty_button")));
  } else {
    const progress = viewData.job && !viewData.job.done
      ? el("div", { class: "progress-wrap" },
          el("span", {}, t("scanning")),
          el("div", { class: "progress" }, el("i", { style: `width:${viewData.job.progress ?? 0}%` })))
      : "";
    body = el("div", {},
      progress,
      el("p", { class: "hint" }, t("read_only_note")),
      filtersCard(),
      findingsTable(),
      summaryCards(),
      settingsCard());
  }
  const foot = el("footer", { class: "foot" },
    el("span", {}, t("read_only_note")),
    el("div", { class: "row" },
      el("label", { class: "field", style: "margin:0" },
        el("span", {}, t("report_format")),
        el("select", { id: "report-format" },
          el("option", { value: "md" }, "Markdown (.md)"),
          el("option", { value: "json" }, "JSON (.json)"))),
      el("button", {
        class: "btn primary big",
        onclick: saveReport,
        disabled: !viewData?.result || null,
      }, t("save_report"))));
  const app = el("div", { class: "app" },
    renderSidebar(),
    el("main", { class: "main" }, head, el("div", { class: "content" }, statRow, body), foot));
  document.querySelector("#root").replaceChildren(app);
}

await refresh();
