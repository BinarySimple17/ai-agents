#!/usr/bin/env bash
# scripts/tests/test-ritual-scripts.sh — self-test ритуальных скриптов
# new-session.sh / close-session.sh (ревью S28: I6 — скрипты мутируют git-состояние,
# ручной прогон регрессом не заменяется).
#
# Механика: одноразовый git worktree --detach от HEAD в mktemp-каталоге — все мутации
# в песочнице, рабочий checkout не трогается. Тестируемые скрипты и Makefile
# копируются из ИСХОДНОГО дерева (гейт проверяет текущий код, не последний коммит).
# Кейсы с clean-state: I1 — с честным clean-state (красным в песочнице по посторонней
# причине: нет .env), но с сентинелом RITUAL_SELFTEST — вложенный init.sh НЕ рекурсивно
# зовёт этот же self-test (ревью I-2); причина отказа I1 доказывается grep'ом вывода
# («progress.md has been updated»), не только кодом выхода. I3 — с
# CLOSE_SESSION_CLEANSTATE=0: единственный источник exit 1 — dirty-check (ревью I-1:
# без этого кейс зелёный даже без фикса, clean-state краснеет сам по себе).
#
# Кейсы:
#   C1-регресс: make/direct new-session без ROLE (make передаёт пустую строку) → exit 0
#   I4: new-session без F → в шапке и реестре «— (сессия без фичи…)», не плейсхолдер
#   fail-closed: close-session на planned-сессии → exit 1, файл не мутирует
#   I3-регресс: грязь вне allowlist → exit 1 ДО мутаций, шапка остаётся ◐
#   I1-регресс: красный clean-state (placeholder progress.md) → exit 1 ДО мутаций
#   пустой MSG-файл → exit 2 до мутаций
#   EOL: вставка в CRLF-реестр сохраняет CRLF (Windows-чекахаут)
#   C1 (ревью S30): коммит в песочнице при стерильном git-конфиге (env-identity —
#               GIT_CONFIG_GLOBAL/SYSTEM → пустые файлы = чистый CI-раннер)
#   happy path: полный цикл close-session (статус/реестр/«Текущее состояние»/archive/
#               commit из MSG-файла) в песочнице
#
# Exit: 0 — все кейсы зелёные, 1 — есть провалы. Вызывается из ./init.sh.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

PASS=0
FAIL=0
LAST_OUT=""   # вывод последней assert_rc-команды — для проверок причины отказа
ok()  { echo "  [PASS] $1"; PASS=$((PASS + 1)); }
bad() { echo "  [FAIL] $1"; FAIL=$((FAIL + 1)); }
# assert_rc при провале печатает хвост вывода команды — иначе отказ close-session
# (fail-closed молча глотает stderr в >/dev/null) не диагностируется по логу CI
# (живой CI 2026-11-25: 7 отказов без причины в логе)
assert_rc()  {
  local want="$1" desc="$2"; shift 2
  local out; out="$("$@" 2>&1)"; local rc=$?
  LAST_OUT="$out"
  if [ "$rc" -eq "$want" ]; then
    ok "$desc"
  else
    bad "$desc (exit $rc, ожидался $want)"
    echo "$out" | tail -15 | sed 's/^/      | /'
  fi
}
# Проверка ПРИЧИНЫ отказа (предложение 3, живой CI 2026-11-25): кейс «ожидаем
# отказ» зелёный по любой причине бесполезен — сверяем текст ошибки. Вывод берётся
# из LAST_OUT последней assert_rc (образец — bespoke-проверка I1)
assert_last_out() {
  local desc="$1"; shift
  if grep -q "$@" <<<"$LAST_OUT"; then
    ok "$desc"
  else
    bad "$desc — в выводе отказа нет шаблона: $*"
  fi
}
assert_grep() { local desc="$1"; shift; grep -q "$@" 2>/dev/null && ok "$desc" || bad "$desc"; }

WORK="$(mktemp -d)"
cleanup() { git worktree remove --force "$WORK" >/dev/null 2>&1; rm -rf "$WORK" 2>/dev/null; }
trap cleanup EXIT

# Ревью S30 C1: CI-раннер и свежий клон без глобального git-identity — setup-коммит
# и happy-path close-session (git commit внутри песочницы) падали бы rc=128
# «Author identity unknown». env-identity герметична: не пишет в config (worktree
# делит .git/config с основным репо — repo-local `git config` загрязнил бы его),
# приоритет env выше config — все коммиты self-test'а работают в чистом окружении.
export GIT_AUTHOR_NAME="ritual-selftest"
export GIT_AUTHOR_EMAIL="ritual-selftest@example.invalid"
export GIT_COMMITTER_NAME="ritual-selftest"
export GIT_COMMITTER_EMAIL="ritual-selftest@example.invalid"

git worktree add --detach "$WORK" HEAD >/dev/null 2>&1 || {
  echo "ERROR: не удалось создать песочницу-worktree от HEAD" >&2
  exit 1
}
echo "=== Ritual Scripts Self-Test (worktree: $WORK) ==="
cp "$ROOT/scripts/new-session.sh" "$ROOT/scripts/close-session.sh" "$ROOT/scripts/archive.sh" "$ROOT/scripts/clean-state-check.sh" "$WORK/scripts/"
cp "$ROOT/Makefile" "$WORK/Makefile"
# Гейт должен тестировать ТЕКУЩИЙ код, а dirty-check close-session честно отказывает
# на untracked-скриптах вне allowlist — фиксируем копии setup-коммитом в песочнице
git -C "$WORK" add scripts/ Makefile
git -C "$WORK" commit -m "self-test setup: тестируемые скрипты" >/dev/null
cd "$WORK"

# --- Регрессия C1 (ревью S30): герметичность git-identity песочницы ---
# CI-раннер и свежий клон не имеют глобального git-конфига: коммиты self-test'а
# (setup выше и happy-path close-session ниже) обязаны проходить в стерильном
# окружении. Красный на коде до фикса: rc=128 «Author identity unknown»
# (воспроизведено ревьюером в чистом HOME; локально зелёный только из-за
# глобальной конфигурации разработчика).
_identity_probe="$(mktemp)"; : > "$_identity_probe"
(
  cd "$WORK"
  export GIT_CONFIG_GLOBAL="$_identity_probe" GIT_CONFIG_SYSTEM="$_identity_probe"
  printf '\n# self-test C1: probe (ревью S30 — git-identity)\n' >> Makefile
  git add Makefile
  git commit -m "self-test C1: коммит в стерильном окружении identity" >/dev/null
  _rc=$?
  # провал регрессии не должен каскадить: песочница чиста и при красном кейсе
  git reset --hard -q HEAD >/dev/null 2>&1
  exit "$_rc"
) && ok "C1: коммит в песочнице при стерильном git-конфиге (env-identity)" \
  || bad "C1: коммит в песочнице при стерильном git-конфиге (env-identity не задана)"
rm -f "$_identity_probe"
# Ревью-2 S30 Minor-4: repo-local identity (общий .git/config с worktree) замаскировал бы
# провал регрессии — кейс остался бы зелёным даже после удаления env-identity. Fail-closed:
# обнаружено маскирование — Suite красная с внятной причиной (не «чинить» пробу config'ом)
if [ -n "$(git config --local --get user.name 2>/dev/null || true)" ]; then
  bad "C1: repo-local identity в .git/config — bite регрессии замаскирован (не задавать user.name в config проекта; env-identity self-test'а — единственный источник)"
else
  ok "C1: repo-local identity отсутствует — bite регрессии жив"
fi

# --- Хуки исполняемы в индексе (живой CI 2026-11-25): init.sh:14 делает chmod +x
# .githooks/* — на Linux git видит смену прав (core.filemode=true) и оба хука
# становятся «изменёнными» вне allowlist → close-session отказывает всегда после
# любого ./init.sh. Регрессия читает ИНДЕКС ОСНОВНОГО репо (-C "$ROOT": cwd здесь —
# песочница-worktree со СВОИМ индексом, замороженным на момент создания), поэтому
# красная на 100644 даже на Windows (где сам эффект не воспроизводится) ---
if [ -z "$(git -C "$ROOT" ls-files -s .githooks/pre-commit .githooks/pre-push | awk '$1 != "100755"')" ]; then
  ok "гит-хуки исполняемы в индексе (100755) — chmod в init.sh на Linux не даёт фантомной грязи"
else
  bad "хуки .githooks не 100755 в индексе — на Linux init.sh:chmod делает их «изменёнными» (грязь вне allowlist, close-session отказывает после ./init.sh)"
fi

# Сентинел против рекурсии self-test → clean-state → init.sh → self-test (ревью I-2)
export RITUAL_SELFTEST=1

FIX_S="S99C"
NEW_SESS=(bash scripts/new-session.sh)
CLOSE_SESS=(bash scripts/close-session.sh)

# --- C1: make-слой передаёт ROLE="" — дефолт «закрывает» должен выживать ---
assert_rc 0 "direct new-session без ROLE — dry-run exit 0 (C1-регресс)" \
  "${NEW_SESS[@]}" S=S99A TITLE=probe F=feat-011 --dry-run
if command -v make >/dev/null 2>&1; then
  assert_rc 0 "make new-session без ROLE — dry-run exit 0 (C1-регресс)" \
    make new-session S=S99A TITLE=probe F=feat-011 FLAGS=--dry-run
fi

# --- I4: сессия без F → harness-конвенция в шапке и реестре, не плейсхолдер ---
assert_rc 0 "new-session без F — exit 0" "${NEW_SESS[@]}" S=S99B TITLE="Без фич"
assert_grep "шапка S99B: роль = harness-конвенция (I4)" \
  'Роль по фиче: — (сессия без фичи, states не меняются)' solution/sessions/S99B_session.md
assert_grep "реестр: строка S99B с harness-конвенцией (I4)" \
  '— (сессия без фичи, states не меняются)' <(grep '| S99B |' solution/sessions.md)
# EOL: конвенция файла сохраняется — концы строк вставленной строки = концы строк файла
# (bash-чек $'\r', не od/grep-пайп — MSYS искажает аргументы с бэкслешами)
ROW=$(grep '| S99B |' solution/sessions.md)
FIRST_LINE=$(head -1 solution/sessions.md)
if [[ "$ROW" == *$'\r'* && "$FIRST_LINE" == *$'\r'* ]] || [[ "$ROW" != *$'\r'* && "$FIRST_LINE" != *$'\r'* ]]; then
  ok "вставленная строка реестра сохранила концы строк файла (EOL-preserving)"
else
  bad "EOL вставленной строки ($ROW) не совпал с конвенцией файла"
fi

# --- fail-closed: planned-сессия не закрывается ---
assert_rc 1 "close-session на planned-сессии — отказ (exit 1)" "${CLOSE_SESS[@]}" S=S99B --dry-run
assert_last_out "planned-сессия: причина отказа — не ◐ (предложение 3)" 'не в статусе «◐'
assert_grep "planned-сессия не мутировала" 'Статус: \[ \] не начата' solution/sessions/S99B_session.md

# --- фикстура закрывающей сессии: create + ◐ + гейты + отчёт (feat-001 уже passing в HEAD) ---
assert_rc 0 "new-session фикстуры S99C (закрывает feat-001)" \
  "${NEW_SESS[@]}" S=$FIX_S TITLE="Фикстура закрытия" F=feat-001
node -e '
const fs = require("fs");
const plain = (t, from, to, what) => { if (!t.includes(from)) throw new Error(what); return t.split(from).join(to); };
let md = fs.readFileSync("solution/sessions/S99C_session.md", "utf8");
md = plain(md, "| Статус: [ ] не начата", "| Статус: ◐ в работе", "status");
md = plain(md, "- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]", "- ARCH-GATE: ✅ compliant — self-test ritual-scripts", "arch");
md = plain(md, "- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]", "- REVIEW-GATE: ✅ Ready to merge: Yes + abcdef12345 (self-test)", "review");
md = plain(md, "  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]", "  - Self-test: механика close-session в песочнице", "report");
fs.writeFileSync("solution/sessions/S99C_session.md", md);
' || bad "фикстура S99C не собралась (node)"
printf '%s' "self-test: механика закрытия сессий в песочнице" > close-msg.txt

# --- I3: грязь вне allowlist → отказ до мутаций (dirty-check идёт раньше clean-state;
# clean-state глушим — иначе песочница краснеет сама по себе и кейс ложноположителен,
# ревью I-1) ---
printf 'rogue\n' > rogue.txt
assert_rc 1 "грязь вне allowlist → отказ (exit 1, I3-регресс)" \
  env CLOSE_SESSION_CLEANSTATE=0 "${CLOSE_SESS[@]}" S=$FIX_S MSG=close-msg.txt
assert_last_out "I3: причина отказа — именно грязь вне allowlist (предложение 3)" 'вне allowlist'
assert_grep "после отказа мутаций нет — шапка всё ещё ◐ (I3)" 'Статус: ◐ в работе' solution/sessions/${FIX_S}_session.md
rm -f rogue.txt

# --- I1: красный clean-state (placeholder progress.md) → отказ до мутаций; причина —
# именно clean-state — доказывается текстом вывода, не только кодом выхода (ревью I-1) ---
printf '**Last Updated:** YYYY-MM-DD\n' > progress.md
I1_OUT="$("${CLOSE_SESS[@]}" S=$FIX_S MSG=close-msg.txt 2>&1)"; I1_RC=$?
[ "$I1_RC" -eq 1 ] && ok "красный clean-state → отказ до мутаций (I1-регресс, exit 1)" \
  || bad "I1-регресс (exit $I1_RC, ожидался 1)"
if grep -q "progress.md has been updated" <<<"$I1_OUT"; then
  ok "причина отказа — clean-state по progress.md (I1, bite-доказуемо)"
else
  bad "в выводе нет отказа по progress.md — причина отказа не доказана (I1)"
fi
# BL-039: при красных проверках 1–5 init.sh не гоняется (short-circuit)
if grep -q "\[SKIP\] ./init.sh" <<<"$I1_OUT" && ! grep -q "running ./init.sh" <<<"$I1_OUT"; then
  ok "clean-state: init.sh пропущен при FAIL>0 (BL-039, short-circuit)"
else
  bad "clean-state прогнал init.sh при красных проверках (BL-039)"
fi
assert_grep "после clean-state-отказа мутаций нет — шапка ◐ (I1)" 'Статус: ◐ в работе' solution/sessions/${FIX_S}_session.md
git checkout -- progress.md

# --- I-3: S27-стиль роли «— …» (не буквальная «без фич») распознаётся как no-feature ---
assert_rc 0 "new-session S99D (без F)" "${NEW_SESS[@]}" S=S99D TITLE="S27-стиль роли"
sed -i 's|Статус: \[ \] не начата|Статус: ◐ в работе|' solution/sessions/S99D_session.md
sed -i 's|^Роль по фиче: .*|Роль по фиче: — (финальные сессии фич — S04/S05)|' solution/sessions/S99D_session.md
sed -i 's|^- ARCH-GATE: .*|- ARCH-GATE: ✅ compliant — self-test (S27-стиль)|' solution/sessions/S99D_session.md
sed -i 's|^- REVIEW-GATE: .*|- REVIEW-GATE: ✅ Ready to merge: Yes + abcdef12345 (self-test)|' solution/sessions/S99D_session.md
sed -i 's|^  - \[Task:.*|  - Self-test: распознавание S27-стиля роли|' solution/sessions/S99D_session.md
# MSG передаётся и в dry-run: close-msg.txt от предыдущих кейсов должен исключаться
assert_rc 0 "close-session распознаёт S27-стиль роли «— …» (I-3-регресс)" \
  "${CLOSE_SESS[@]}" S=S99D MSG=close-msg.txt --dry-run

# --- пустой MSG-файл → отказ до мутаций ---
: > empty-msg.txt
assert_rc 2 "пустой MSG-файл → отказ (exit 2)" \
  env CLOSE_SESSION_CLEANSTATE=0 "${CLOSE_SESS[@]}" S=$FIX_S MSG=empty-msg.txt
assert_last_out "пустой MSG: причина отказа — валидация MSG (предложение 3)" 'MSG обязателен'
rm -f empty-msg.txt

# BL-017: зафиксировать фактическую конвенцию EOL до цикла закрытия — после шага 3
# файл обязан сохранить её (на LF-раннере «смешанных EOL» не бывает, проверка ниже
# тривиально зелёная; сравнение до/после ловит и полный перевод файла в LF).
EOL_BEFORE=$(node -e 'process.stdout.write(require("fs").readFileSync("solution/sessions.md","utf8").includes("\r\n")?"crlf":"lf")')

# --- happy path: полный цикл в песочнице (clean-state глушен self-test hook'ом) ---
assert_rc 0 "полный цикл close-session — exit 0" \
  env CLOSE_SESSION_CLEANSTATE=0 "${CLOSE_SESS[@]}" S=$FIX_S MSG=close-msg.txt SUMMARY="self-test полного цикла"
[ -f "solution/sessions/archive/${FIX_S}_session.md" ] \
  && ok "файл сессии перенесён в archive/" || bad "файл сессии не уехал в archive/"
assert_grep "статус шапки → ✅" 'Статус: ✅' solution/sessions/archive/${FIX_S}_session.md
assert_grep "реестр: строка → ✅" '| S99C |.*✅' solution/sessions.md
assert_grep "«Текущее состояние» → строка последней закрытой" \
  '^[- ]*Последняя ✅: S99C — ' solution/sessions.md
assert_grep "коммит из MSG-файла создан" 'механика закрытия сессий' <(git log -1 --format=%s)
# BL-017: пересборка «Текущего состояния» не смешивает концы строк (CRLF-фикстура
# на Windows-чекахауте; на LF-раннере проверка тривиально зелёная)
node -e '
const raw = require("fs").readFileSync("solution/sessions.md", "utf8");
const crlf = (raw.match(/\r\n/g) || []).length;
const lf = (raw.match(/(?<!\r)\n/g) || []).length;
if (crlf > 0 && lf > 0) { console.error("смешанные EOL: CRLF=" + crlf + ", LF=" + lf); process.exit(1); }
' && ok "archive.sh: «Текущее состояние» не смешал EOL (BL-017)" \
  || bad "archive.sh: смешанные EOL в sessions.md (BL-017)"
EOL_AFTER=$(node -e 'process.stdout.write(require("fs").readFileSync("solution/sessions.md","utf8").includes("\r\n")?"crlf":"lf")')
[ "$EOL_BEFORE" = "$EOL_AFTER" ] \
  && ok "archive.sh: конвенция EOL файла сохранена ($EOL_BEFORE, BL-017)" \
  || bad "archive.sh: EOL файла изменился ($EOL_BEFORE → $EOL_AFTER, BL-017)"
# BL-068: строка реестра закрытой сессии после archive ведёт в sessions/archive/
assert_grep "реестр: href закрытой сессии → archive/ (BL-068)" \
  '| S99C | \[sessions/archive/S99C_session\.md\](sessions/archive/S99C_session\.md) |' solution/sessions.md
# ...и КАЖДАЯ ✅-строка реестра ссылается на существующий файл (0 битых href)
node -e '
const fs = require("fs");
const path = require("path");
const md = fs.readFileSync("solution/sessions.md", "utf8");
const bad = [];
for (const line of md.split(/\r?\n/)) {
  if (!line.startsWith("| ")) continue;
  const closed = /\|\s*✅/.test(line);
  const id = line.split("|")[1].trim();
  const cell = (line.split("|")[2] || "").trim();
  const link = cell.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
  const target = link ? link[2] : (/^sessions\/[^/]+_session\.md$/.test(cell) ? cell : null);
  if (!target) continue;
  const name = path.basename(target);
  const rootRel = "sessions/" + name;
  const archRel = "sessions/archive/" + name;
  const rootExists = fs.existsSync(path.join("solution", rootRel));
  const archExists = fs.existsSync(path.join("solution", archRel));
  // Строка со «стале»-размещением: корневого файла нет, а архивный есть —
  // битое состояние независимо от статуса (BL-068 I-1: ⬜-строка закрытой сессии).
  if (target !== archRel && !rootExists && archExists) {
    bad.push(id + " stale: root missing, archive exists");
    continue;
  }
  if (closed && !fs.existsSync(path.join("solution", target))) bad.push(id + " → " + target);
}
if (bad.length) { console.error("битые href: " + bad.join("; ")); process.exit(1); }
' && ok "реестр: все ✅-строки ссылаются на существующий файл (BL-068)" \
  || bad "реестр: битые href у ✅-строк (BL-068)"

# BL-068 I-4: fail-closed — ✅-строка без файла ни в корне, ни в archive/ → exit 1
node -e '
const fs = require("fs");
fs.appendFileSync("solution/sessions.md",
  "\n| S99X | [sessions/S99X_session.md](sessions/S99X_session.md) | фикстура fail-closed | агент | — | — | 0.1 | P3 | ✅ 2026-12-05 |\n");
'
assert_rc 1 "archive.sh: ✅-строка без файла → exit 1 (BL-068 fail-closed)" bash scripts/archive.sh
assert_last_out "BL-068: причина отказа — несуществующие файлы" 'несуществующие файлы'
node -e '
const fs = require("fs");
const p = "solution/sessions.md";
const raw = fs.readFileSync(p, "utf8");
const eol = raw.includes("\r\n") ? "\r\n" : "\n";
fs.writeFileSync(p, raw.split(/\r?\n/).filter((l) => !l.startsWith("| S99X |")).join(eol));
'
# BL-068 I-4: «голый» путь (без markdown-ссылки) ретаргетится на archive/
node -e '
const fs = require("fs");
fs.mkdirSync("solution/sessions/archive", { recursive: true });
fs.writeFileSync("solution/sessions/archive/S99E_session.md", "# S99E — фикстура\n");
fs.appendFileSync("solution/sessions.md",
  "\n| S99E | sessions/S99E_session.md | фикстура голого пути | агент | — | — | 0.1 | P3 | ✅ 2026-12-05 |\n");
'
assert_rc 0 "archive.sh: голый путь ретаргетится без ошибки (BL-068)" bash scripts/archive.sh
assert_grep "BL-068: голый путь → sessions/archive/S99E_session.md" \
  '| S99E | sessions/archive/S99E_session\.md |' solution/sessions.md
node -e '
const fs = require("fs");
const p = "solution/sessions.md";
const raw = fs.readFileSync(p, "utf8");
const eol = raw.includes("\r\n") ? "\r\n" : "\n";
fs.writeFileSync(p, raw.split(/\r?\n/).filter((l) => !l.startsWith("| S99E |")).join(eol));
fs.rmSync("solution/sessions/archive/S99E_session.md", { force: true });
'

echo ""
echo "Ritual scripts self-test: $PASS passed, $FAIL failed."
[ "$FAIL" -eq 0 ] && exit 0
exit 1
