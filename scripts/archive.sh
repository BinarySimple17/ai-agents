#!/usr/bin/env bash
# scripts/archive.sh — перенос закрытых сессий и беклогов в archive/ (см. solution/README.md).
#
# Запускается при закрытии сессии (End of Session в AGENTS.md): make archive.
#   1. Сессия закрыта, если в шапке файла (первые 20 строк) «Статус:» содержит ✅ —
#      файл переносится solution/sessions/ → solution/sessions/archive/.
#      S00_session.md (канон) и TEMPLATE_session.md не архивируются никогда.
#   2. Беклог закрыт, если в шапке «Статус:» содержит «закрыт» —
#      solution/backlog/BL-*.md → solution/backlog/archive/.
#   3. Анти-раздувание: раздел «Текущее состояние» в solution/sessions.md приводится
#      к ОДНОЙ строке статуса последней закрытой сессии (подробности — в файле сессии).
#   4. Ретаргет ссылок реестра: строка закрытой сессии (в т.ч. status-drift ⬜/◐)
#      ведёт на sessions/archive/SNN_session.md, label выравнивается; битая цель
#      у ✅-строки — fail-closed ошибка (BL-068).
#
# Скрипт идемпотентен: повторный запуск ничего не ломает. Требуется node.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
command -v node >/dev/null 2>&1 || { echo "ERROR: node required (see verify-feature.sh)" >&2; exit 2; }
SESSIONS="$ROOT/solution/sessions"
BACKLOG="$ROOT/solution/backlog"
SESSIONS_MD="$ROOT/solution/sessions.md"

moved=0

# ── 1. Закрытые сессии → sessions/archive/ ─────────────────────────────────────
mkdir -p "$SESSIONS/archive"
for f in "$SESSIONS"/*.md; do
  [ -e "$f" ] || break
  name="$(basename "$f")"
  case "$name" in
    S00_session.md|TEMPLATE_session.md) continue ;;
  esac
  if head -20 "$f" | grep -q 'Статус:.*✅'; then
    mv "$f" "$SESSIONS/archive/"
    echo "archived: solution/sessions/archive/$name"
    moved=$((moved + 1))
  fi
done

# ── 2. Закрытые беклоги → backlog/archive/ ─────────────────────────────────────
# HTML-комментарии срезаются до проверки: легенда «<!-- открыт | закрыт … -->» в строке
# статуса не должна считаться признаком закрытия (ловушка BL-006, 2026-11-19)
mkdir -p "$BACKLOG/archive"
for f in "$BACKLOG"/BL-*.md; do
  [ -e "$f" ] || break
  name="$(basename "$f")"
  if head -10 "$f" | sed 's/<!--.*-->//' | grep -qi 'Статус:.*закрыт'; then
    mv "$f" "$BACKLOG/archive/"
    echo "archived: solution/backlog/archive/$name"
    moved=$((moved + 1))
  fi
done

# ── 2b. Ретаргет ссылок реестра (BL-068): закрытая сессия уехала в archive/ ─────
# Строка реестра после переноса файла должна вести на sessions/archive/SNN_session.md;
# fail-closed: ✅-строка, чей файл не найден ни в корне, ни в archive/, — ошибка.
node -e '
const fs = require("fs");
const path = require("path");
const p = process.argv[1];
const raw = fs.readFileSync(p, "utf8");
const eol = raw.includes("\r\n") ? "\r\n" : "\n";
const lines = raw.split(/\r?\n/);
const missing = [];
let fixed = 0;
for (let i = 0; i < lines.length; i++) {
  const line = lines[i];
  if (!line.startsWith("| ")) continue;
  const closed = /\|\s*✅/.test(line);
  const id = line.split("|")[1].trim();
  const cells = line.split("|");
  const cell = (cells[2] || "").trim();
  const link = cell.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
  const target = link ? link[2] : (/^sessions\/[^/]+_session\.md$/.test(cell) ? cell : null);
  if (!target) continue;
  const name = path.basename(target);
  const rootRel = "sessions/" + name;
  const archRel = "sessions/archive/" + name;
  const rootExists = fs.existsSync(path.join("solution", rootRel));
  const archExists = fs.existsSync(path.join("solution", archRel));
  if (target !== archRel && !rootExists && archExists) {
    // Файл перенесён в archive/ — ретаргет href и label (независимо от статуса:
    // строка могла остаться ⬜ при закрытом файле — BL-068 I-1).
    cells[2] = " " + (link ? "[" + archRel + "](" + archRel + ")" : archRel) + " ";
    lines[i] = cells.join("|");
    fixed++;
  } else if (target === archRel && link && link[1] !== archRel) {
    // href уже архивный, label отстал — выровнять отображаемый путь.
    cells[2] = " [" + archRel + "](" + archRel + ") ";
    lines[i] = cells.join("|");
    fixed++;
  } else if (closed && !rootExists && !archExists) {
    missing.push(id + " → " + target);
  }
}
if (missing.length) {
  console.error("ERROR: реестр sessions.md: ✅-строки ссылаются на несуществующие файлы: " + missing.join("; "));
  process.exit(1);
}
if (fixed) {
  fs.writeFileSync(p, lines.join(eol));
  console.log("sessions.md: href закрытых сессий → archive/: исправлено " + fixed);
} else {
  console.log("sessions.md: href закрытых сессий — все корректны");
}
' "$SESSIONS_MD"

# ── 3. «Текущее состояние» — только последняя закрытая сессия ─────────────────
# EOL-preserving (BL-017): файл на Windows-чекахауте — CRLF; секция пересобирается
# построчно и пишется тем же EOL, что и остальной файл (образец — close-session.sh).
node -e '
const fs = require("fs");
const p = process.argv[1];
const raw = fs.readFileSync(p, "utf8");
const eol = raw.includes("\r\n") ? "\r\n" : "\n";
const lines = raw.split(/\r?\n/);
const start = lines.findIndex((l) => l.trim() === "## Текущее состояние");
if (start === -1) { console.log("sessions.md: section not found — skip"); process.exit(0); }
let end = lines.findIndex((l, i) => i > start && /^## /.test(l));
if (end === -1) end = lines.length;
const keep = lines.slice(start, end).filter((l) => /^[- ]*Последняя ✅/.test(l)).pop();
const rebuilt = [
  "## Текущее состояние",
  "",
  "> Обновляется при закрытии сессии (clock-out — `AGENTS.md`); проверка — `make check`.",
  "> В разделе — ТОЛЬКО статус последней закрытой сессии; подробности исполнения —",
  "> в файле самой сессии (закрытые переносятся `make archive` в sessions/archive/).",
];
if (keep) { rebuilt.push("", keep); }
rebuilt.push("");
lines.splice(start, end - start, ...rebuilt);
fs.writeFileSync(p, lines.join(eol));
console.log("sessions.md: «Текущее состояние» → " + (keep ? "1 строка (последняя закрытая)" : "пусто (нет закрытых сессий)"));
' "$SESSIONS_MD"

echo ""
if [ "$moved" -eq 0 ]; then
  echo "Nothing to archive (нет файлов со статусом ✅/закрыт вне archive/)."
else
  echo "Archived: $moved file(s)."
fi
