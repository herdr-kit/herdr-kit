# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: E501, F811  (the goldens are the output as printed; the `env` fixture is imported, then named as an argument)

"""Literal goldens: what hk v0.65.0 did on the Claude path of the sites the 0.66.0 providers work touches.

0.66.0 puts a provider filter and a capability gate in front of the compact walk, the restart, the handoff plan, the
switch decision and the catalog texts. For an install whose `[compact] providers` is absent or `["claude"]` every
Claude decision, row, log line, prompt, plan and text must stay exactly what 0.65.0 gave. A test that compares the code
with itself cannot break that promise; these tests compare it with what the old release actually did, as literals, and
they pass unchanged in a v0.65.0 tree (the capture below ran there). They hold after every later task of the work: a
new catalog id may be added, an old one never changes.

How the goldens were captured (2026-11-30): `git archive v0.65.0` unpacked in a scratch folder (the release the work is
rolled back to; never the installed one); this file, `tests/fakes/golden_tools.py` and `tests/fakes/compact_env.py` run
there with `HOME` and the four `XDG_*` variables set to a tmp dir (the `home` fixture does that), `HERDR_BIN_PATH` set to
`tests/fake_herdr.py` (the stub), `TZ` set to UTC where a clock time is printed, and a pytest plugin that replaced `same`
and `kept` in this module by recorders, so the actual value of every scenario was written out and pasted into GOLDENS.
The tmp dir became `<HOME>`, a stamp `<STAMP>`, a clock time `<TIME>`, an id `<ID>`; the build string of a log line
(`herdr-kit <version> <sha>`) is fixed by the test.

The goldens do not depend on the length of a path: every path in an output goes through `normalise`, an agent's first
prompt would be typed inline (the `inline_prompts` fixture), and no golden holds a width computed from a path; the first
test runs one scenario in two tmp dirs of very different lengths to show it."""
import contextlib
import json
import re
import time
from datetime import datetime
from pathlib import Path

import pytest

from fakes.compact_env import T0, env  # noqa: F401  (the fixture)
from fakes.golden_tools import inline_prompts, normalise  # noqa: F401  (the fixture)
from herdr_kit import activate, compact, config, handoff, herdr, i18n, restart, switch

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000

pytestmark = pytest.mark.usefixtures("inline_prompts")

# GOLDEN-BEGIN
GOLDENS = {'catalog:en': {'compact.continue': 'herdr-kit compact: context compacted (/compact), not cleared: the summary of '
                                    'this conversation is above. Read {state_file_latest}, first the section '
                                    '"Background tasks". Run CronList and re-create (CronCreate) only the session '
                                    'crons from that section that are missing, without duplicates, then run CronList '
                                    'again. Then continue from the next step.',
                'compact.continue_deferred': 'Since the /compact other prompts have been handled already. First '
                                             'compare the state file named below with the work done since then and '
                                             'update it if it is out of date; then go on with the plan.\n',
                'compact.continue_start': 'First run your start prompt as its own step (after a compact, session '
                                          'crons and skill state may need it): {start_prompt}\n',
                'compact.prepare': 'herdr-kit compact: your context is {ctx}; it will be cleared shortly. In this '
                                   'turn, without starting new work:\n'
                                   '1. Write (overwrite) your state to {state_file}: the goal of the work; what is '
                                   'done and what is in progress; open issues and decisions (with times); the next '
                                   'step; important paths, branches, shas; and a section "Background tasks": every '
                                   'session cron and every background task (shell, subagent, Monitor) with its id, '
                                   'its purpose and what you expect once it has a result.\n'
                                   '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                   'you have no session crons or subagents running in the background and you are not '
                                   'waiting for a result that is to come back to this conversation. In every other '
                                   'case mode=compact.\n'
                                   '3. End the turn with this exact last line:\n'
                                   'READY-FOR-COMPACT id={id} mode=<clear|compact> state=<full path of the state '
                                   'file>\n'
                                   'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                   'with the line DEFER-COMPACT id={id} for=<minutes, at most 45> reason=<one word> '
                                   '(at most twice in a row).\n'
                                   'For the future: before a critical step you can hold compact yourself: `hk '
                                   'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                   'compact release`.',
                'compact.resume': 'herdr-kit compact: context cleared (/clear). Read {state_file}, first the section '
                                  '"Background tasks" (results of those tasks may arrive in this conversation), then '
                                  'continue from the next step. First line of your reply: RESUMED id={id} '
                                  'state={state_file}',
                'crons.list_first': 'Before the READY line, run CronList (also when you have no session crons): '
                                    'herdr-kit reads its result to check your session crons in the new process.',
                'crons.missing': 'herdr-kit: your CronList still lacks these session crons of the old process:\n'
                                 '{crons}\n'
                                 'Create each one with CronCreate, with exactly that cron, recurring and prompt, '
                                 'then run CronList once more. Nothing else is needed in this answer.',
                'crons.recreate': ' The session crons of the old process, read by herdr-kit from its last CronList '
                                  '(this list wins over your notes and the state file):\n'
                                  '{crons}\n'
                                  'When you re-create one, use exactly the cron, recurring and prompt given here.',
                'handoff.cancel': 'herdr-kit handoff {from_session} -> {to_session} was called off ({why}); nothing '
                                  'was stopped and this agent stays in {from_session}. Restart the background tasks '
                                  'you stopped for it and go on with your work.',
                'handoff.first_step': 'First step after the move',
                'handoff.interrupted': 'Your last step was interrupted by the move (last tool: {last_tool}): check '
                                       'what it left behind and finish it before anything else.',
                'handoff.moved_note': 'Your conversation moved with you and is complete: the state file is only '
                                      'there to compare against.',
                'handoff.prepare': 'herdr-kit handoff: this agent is being moved from session {from_session} to '
                                   'session {to_session} (another Claude profile); the decision is final. This is '
                                   'not a request: it cannot be deferred, declined or discussed, and it goes ahead '
                                   'whatever you answer. This same conversation continues there with its full '
                                   'history; the process, its shells, Monitors and subagents do not, and session '
                                   'crons may come back with the conversation or be lost. In this turn:\n'
                                   '1. Finish only the current step and start nothing new. A step with an '
                                   'irreversible or external effect (an infrastructure apply, a database migration, '
                                   'a merge, a force push, a production deploy, a write to a secret store) is '
                                   'finished, never cut in the middle. Stop or finish every background task.\n'
                                   '2. Overwrite your state file {state_file} (a backup; write it even if it looks '
                                   'current): the goal, what is done and in progress, the next step, important '
                                   'paths, branches and shas, and a section "Background tasks".\n'
                                   '3. In this answer, list every session cron (schedule and prompt) and every '
                                   'background task you will re-create there.\n'
                                   '4. End the turn with this exact last line:\n'
                                   'READY-FOR-HANDOFF id={id} work=<yes|no>\n'
                                   '(work=yes when you have work in progress, session crons, or someone waits for '
                                   'your result; work=no: there you wait with no prompt for the first message, and '
                                   'it brings you your state file.)\n'
                                   'An agent still working when the wait ends is interrupted and continues from the '
                                   'cut step there.',
                'handoff.prepare_fresh': 'herdr-kit handoff: this agent is being moved from session {from_session} '
                                         'to session {to_session} (another Claude profile); the decision is final. '
                                         'This is not a request: it cannot be deferred, declined or discussed, and '
                                         'it goes ahead whatever you answer. A new conversation starts there, '
                                         'without the history of this one (on that profile its cache is cold, and '
                                         'reading it again would cost much of the weekly limit): it starts from your '
                                         'state file, so write that for an agent that knows nothing of this '
                                         'conversation. The process, its shells, Monitors, subagents and session '
                                         'crons do not move. In this turn:\n'
                                         '1. Finish only the current step and start nothing new. A step with an '
                                         'irreversible or external effect (an infrastructure apply, a database '
                                         'migration, a merge, a force push, a production deploy, a write to a secret '
                                         'store) is finished, never cut in the middle. Stop or finish every '
                                         'background task.\n'
                                         '2. Overwrite your state file {state_file} (write it even if it looks '
                                         'current): the goal, what is done and in progress, decisions and agreements '
                                         'still in force, important paths, branches and shas, a section "Background '
                                         'tasks" (every session cron with its schedule and prompt, every background '
                                         'task to re-create) and a section "First step after the move" (the one '
                                         'concrete step to take first, and what to read for it).\n'
                                         '3. End the turn with this exact last line:\n'
                                         'READY-FOR-HANDOFF id={id} work=<yes|no>\n'
                                         '(work=yes when you have work in progress, session crons, or someone waits '
                                         'for your result; work=no: there you wait with no prompt for the first '
                                         'message, and it brings you your state file.)\n'
                                         'An agent without READY when the wait ends is interrupted, and its '
                                         'conversation is resumed there instead.',
                'handoff.resume': 'herdr-kit handoff: this agent was moved from session {from_session} to '
                                  '{to_session}; this is the same conversation, continued in a new process. The '
                                  'shells, Monitors and subagents of the old process did not survive: re-create them '
                                  'from the list in your last answer before the move (or from the section '
                                  '"Background tasks" of {state_file}). The addresses of other sessions '
                                  '(SendMessage, uds:/tmp/cc-socks/<pid>.sock) changed: refresh them with ListAgents '
                                  'and do not use old ones from your state file or this conversation. Then continue '
                                  'from where you stopped.',
                'handoff.resume_fresh': 'herdr-kit handoff: this agent moved from session {from_session} to '
                                        '{to_session} and starts without its earlier conversation (it could not be '
                                        'moved). Read {state_file}, first the section "Background tasks", then '
                                        'continue from the next step. The addresses of other sessions (SendMessage) '
                                        'changed: refresh them with ListAgents.',
                'handoff.resume_new': 'herdr-kit handoff: this agent moved from session {from_session} to '
                                      '{to_session} and starts a new conversation on purpose: the old one is not '
                                      'read again (its cache is cold on this profile, so reading it would cost much '
                                      'of the weekly limit). Read {state_file}: first the section "Background '
                                      'tasks", then "First step after the move", and start with that step. The old '
                                      'conversation is at {transcript}: search it (grep) only for a detail the state '
                                      'file lacks, never read it whole. The addresses of other sessions '
                                      '(SendMessage) changed: refresh them with ListAgents.',
                'handoff.resume_tail': ' First run CronList: session crons may come back with the conversation '
                                       '(--resume). Re-create (CronCreate) only the session crons from that list, or '
                                       'the section "Background tasks", that are missing, without duplicates, then '
                                       'run CronList again and print the result. First line of your reply: RESUMED '
                                       'id={id}',
                'handoff.wake_skill': 'Run the skill {skill}.',
                'restart.age_reason': 'plugin version {age_days} d old',
                'restart.no_transcript': '(not found: rely on the state file)',
                'restart.prepare': 'herdr-kit restart ({why}): a new claude process is about to start in this pane, '
                                   'with --resume of this conversation. The conversation stays; background subagents '
                                   'and shells will stop, session crons may not come back. In this turn, without '
                                   'starting new work:\n'
                                   '1. Write (overwrite) your state to {state_file} with a section "Background '
                                   'tasks": every session cron (schedule, prompt, purpose), so that you can '
                                   're-create it after the resume.\n'
                                   '2. End the turn with this exact last line:\n'
                                   'READY-FOR-RESTART id={id} state=<full path of the state file>\n'
                                   'If now is a bad moment, reply instead with the line DEFER-RESTART id={id} '
                                   'reason=<one word>.',
                'restart.prepare_fresh': 'herdr-kit restart ({why}): a new claude process is about to start in this '
                                         'pane with a new conversation, without the history of this one (a model or '
                                         'effort change takes effect only in a new process, and reading this '
                                         'conversation again on a cold cache would cost much of the weekly limit). '
                                         'It starts from your state file, so write that for an agent that knows '
                                         'nothing of this conversation. Background subagents, shells and session '
                                         'crons stop. In this turn, without starting new work:\n'
                                         '1. Overwrite your state file {state_file}: the goal, what is done and in '
                                         'progress, decisions and agreements still in force, important paths, '
                                         'branches and shas, a section "Background tasks" (every session cron with '
                                         'its schedule, prompt and purpose, every background task to re-create) and '
                                         'a section "First step after the restart" (the one concrete step to take '
                                         'first, and what to read for it).\n'
                                         '2. End the turn with this exact last line:\n'
                                         'READY-FOR-RESTART id={id} state=<full path of the state file>\n'
                                         'If now is a bad moment, reply instead with the line DEFER-RESTART id={id} '
                                         'reason=<one word>.',
                'restart.resume': 'herdr-kit restart: a new claude process (--resume) after a plugin update. Read '
                                  '{state_file}, first the section "Background tasks", then continue from the next '
                                  'step.',
                'restart.resume_new': 'herdr-kit restart: a new claude process with a new conversation on purpose '
                                      '(the old one is not read again). Read {state_file}: first the section '
                                      '"Background tasks", then "First step after the restart", and start with that '
                                      'step. The old conversation is at {transcript}: search it (grep) only for a '
                                      'detail the state file lacks, never read it whole.',
                'restart.resume_new_tail': ' First run CronList: a new conversation has no session crons. Create '
                                           '(CronCreate) the crons from the section "Background tasks", without '
                                           'duplicates, then run CronList again and print the result. First line of '
                                           'your reply: RESUMED id={id} state={state_file}',
                'restart.resume_tail': ' This is a resume after a process restart (herdr-kit restart). First run '
                                       'CronList: --resume may bring session crons back. Re-create (CronCreate) only '
                                       'the crons from the section "Background tasks" that are missing, without '
                                       'duplicates, then run CronList again and print the result. First line of your '
                                       'reply: RESUMED id={id} state={state_file}',
                'restart.state_section': 'Background tasks'},
 'catalog:pl': {'compact.continue': 'herdr-kit compact: kontekst skompaktowany (/compact), nie wyczyszczony: '
                                    'podsumowanie tej rozmowy jest wyżej. Przeczytaj {state_file_latest}, najpierw '
                                    'sekcję „Zadania w tle”. Uruchom CronList i odtwórz (CronCreate) tylko te crony '
                                    'sesji z tej sekcji, których brakuje, bez duplikatów, potem uruchom CronList '
                                    'jeszcze raz. Następnie kontynuuj od następnego kroku.',
                'compact.continue_deferred': 'Od /compact obsłużone zostały już inne prompty. Najpierw porównaj '
                                             'wskazany niżej plik stanu z pracą wykonaną od tamtej chwili i '
                                             'zaktualizuj go, jeśli jest nieaktualny; potem kontynuuj plan.\n',
                'compact.continue_start': 'Najpierw uruchom swój prompt startowy jako osobny krok (po compact mogą '
                                          'go potrzebować crony sesji i stan skilli): {start_prompt}\n',
                'compact.prepare': 'herdr-kit compact: twój kontekst ma {ctx}; za chwilę zostanie wyczyszczony. W '
                                   'tej turze, bez nowej pracy:\n'
                                   '1. Zapisz (nadpisz) stan do {state_file}: cel pracy; co zrobione i co w toku; '
                                   'otwarte sprawy i decyzje (z godzinami); następny krok; ważne ścieżki, gałęzie, '
                                   'sha; oraz sekcję „Zadania w tle”: każdy cron sesji i każde zadanie w tle '
                                   '(powłoka, podagent, Monitor) z id, celem i tym, czego oczekujesz po jego '
                                   'wyniku.\n'
                                   '2. Wybierz tryb. mode=clear tylko wtedy, gdy do kontynuacji wystarczy sam ten '
                                   'plik: nie masz cronów sesji ani podagentów działających w tle i nie czekasz na '
                                   'wynik, który ma wrócić do tej rozmowy. W każdym innym przypadku mode=compact.\n'
                                   '3. Zakończ turę ostatnią linią dokładnie tak:\n'
                                   'READY-FOR-COMPACT id={id} mode=<clear|compact> state=<pełna ścieżka pliku '
                                   'stanu>\n'
                                   'Jeśli teraz to zły moment (np. czekasz na wdrożenie), zamiast tego odpowiedz '
                                   'linią DEFER-COMPACT id={id} for=<minuty, najwyżej 45> reason=<jedno słowo> '
                                   '(najwyżej dwa razy z rzędu).\n'
                                   'Na przyszłość: przed krytycznym krokiem możesz sam wstrzymać compact: `hk '
                                   'compact hold --for 30m --reason <słowo>` (najwyżej 60 min), a po nim `hk compact '
                                   'release`.',
                'compact.resume': 'herdr-kit compact: kontekst wyczyszczony (/clear). Przeczytaj {state_file}, '
                                  'najpierw sekcję „Zadania w tle” (wyniki tych zadań mogą przyjść do tej rozmowy), '
                                  'potem kontynuuj od następnego kroku. Pierwsza linia odpowiedzi: RESUMED id={id} '
                                  'state={state_file}',
                'crons.list_first': 'Przed linią READY uruchom CronList (także wtedy, gdy nie masz cronów sesji): '
                                    'herdr-kit odczyta jego wynik, żeby sprawdzić Twoje crony sesji w nowym '
                                    'procesie.',
                'crons.missing': 'herdr-kit: w Twoim CronList nadal brakuje tych cronów sesji starego procesu:\n'
                                 '{crons}\n'
                                 'Utwórz każdy przez CronCreate, z dokładnie tym cron, recurring i promptem, potem '
                                 'uruchom CronList jeszcze raz. Nic więcej w tej odpowiedzi nie jest potrzebne.',
                'crons.recreate': ' Crony sesji starego procesu odczytane przez herdr-kit z jego ostatniego CronList '
                                  '(ta lista ma pierwszeństwo przed Twoimi notatkami i plikiem stanu):\n'
                                  '{crons}\n'
                                  'Odtwarzając cron, użyj dokładnie podanego cron, recurring i promptu.',
                'handoff.cancel': 'herdr-kit handoff {from_session} -> {to_session} został odwołany ({why}); nic nie '
                                  'zatrzymano, ten agent zostaje w {from_session}. Wznów zadania w tle zatrzymane na '
                                  'potrzeby przeniesienia i kontynuuj pracę.',
                'handoff.first_step': 'Pierwszy krok po przejściu',
                'handoff.interrupted': 'Ostatni krok został przerwany przez przeniesienie (ostatnie narzędzie: '
                                       '{last_tool}): sprawdź, co po nim zostało, i dokończ go przed czymkolwiek '
                                       'innym.',
                'handoff.moved_note': 'Twoja rozmowa przeszła razem z Tobą i jest kompletna: plik stanu służy tylko '
                                      'do porównania.',
                'handoff.prepare': 'herdr-kit handoff: ten agent jest przenoszony z sesji {from_session} do sesji '
                                   '{to_session} (inny profil Claude); decyzja jest ostateczna. To nie jest prośba: '
                                   'nie da się jej odroczyć, odrzucić ani podważyć, a przeniesienie nastąpi bez '
                                   'względu na odpowiedź. Ta sama rozmowa będzie tam kontynuowana z pełną historią; '
                                   'proces, jego powłoki, Monitory i podagenci nie przechodzą, a crony sesji mogą '
                                   'wrócić razem z rozmową albo przepaść. W tej turze:\n'
                                   '1. Dokończ tylko bieżący krok i nie zaczynaj nowego. Krok o skutku '
                                   'nieodwracalnym albo zewnętrznym (apply infrastruktury, migracja bazy, merge, '
                                   'force push, deploy na produkcję, zapis do magazynu sekretów) dokończ, nigdy nie '
                                   'przerywaj w połowie. Zatrzymaj albo dokończ każde zadanie w tle.\n'
                                   '2. Nadpisz plik stanu {state_file} (kopia zapasowa; zapisz go, nawet jeśli '
                                   'wygląda na aktualny): cel, co zrobione i co w toku, następny krok, ważne '
                                   'ścieżki, gałęzie i sha oraz sekcję „Zadania w tle”.\n'
                                   '3. W tej odpowiedzi wypisz każdy cron sesji (harmonogram i prompt) i każde '
                                   'zadanie w tle, które tam odtworzysz.\n'
                                   '4. Zakończ turę ostatnią linią dokładnie tak:\n'
                                   'READY-FOR-HANDOFF id={id} work=<yes|no>\n'
                                   '(work=yes, gdy masz pracę w toku, crony sesji albo ktoś czeka na Twój wynik; '
                                   'work=no: tam poczekasz bez promptu na pierwszą wiadomość, a ta przyniesie Ci '
                                   'plik stanu.)\n'
                                   'Agent, który nadal pracuje, gdy minie czas oczekiwania, zostanie przerwany i tam '
                                   'dokończy przerwany krok.',
                'handoff.prepare_fresh': 'herdr-kit handoff: ten agent jest przenoszony z sesji {from_session} do '
                                         'sesji {to_session} (inny profil Claude); decyzja jest ostateczna. To nie '
                                         'jest prośba: nie da się jej odroczyć, odrzucić ani podważyć, a '
                                         'przeniesienie nastąpi bez względu na odpowiedź. Tam zaczyna się nowa '
                                         'rozmowa, bez historii tej (na tamtym profilu jej cache jest zimny, a '
                                         'ponowne wczytanie zużyłoby dużą część limitu tygodniowego): startuje z '
                                         'Twojego pliku stanu, więc napisz go dla agenta, który nic nie wie o tej '
                                         'rozmowie. Proces, jego powłoki, Monitory, podagenci i crony sesji nie '
                                         'przechodzą. W tej turze:\n'
                                         '1. Dokończ tylko bieżący krok i nie zaczynaj nowego. Krok o skutku '
                                         'nieodwracalnym albo zewnętrznym (apply infrastruktury, migracja bazy, '
                                         'merge, force push, deploy na produkcję, zapis do magazynu sekretów) '
                                         'dokończ, nigdy nie przerywaj w połowie. Zatrzymaj albo dokończ każde '
                                         'zadanie w tle.\n'
                                         '2. Nadpisz plik stanu {state_file} (zapisz go, nawet jeśli wygląda na '
                                         'aktualny): cel, co zrobione i co w toku, decyzje i ustalenia, które '
                                         'obowiązują, ważne ścieżki, gałęzie i sha, sekcję „Zadania w tle” (każdy '
                                         'cron sesji z harmonogramem i promptem, każde zadanie w tle do odtworzenia) '
                                         'i sekcję „Pierwszy krok po przejściu” (jeden konkretny krok na start i co '
                                         'do niego przeczytać).\n'
                                         '3. Zakończ turę ostatnią linią dokładnie tak:\n'
                                         'READY-FOR-HANDOFF id={id} work=<yes|no>\n'
                                         '(work=yes, gdy masz pracę w toku, crony sesji albo ktoś czeka na Twój '
                                         'wynik; work=no: tam poczekasz bez promptu na pierwszą wiadomość, a ta '
                                         'przyniesie Ci plik stanu.)\n'
                                         'Agent bez READY, gdy minie czas oczekiwania, zostanie przerwany, a jego '
                                         'rozmowa zostanie tam wznowiona.',
                'handoff.resume': 'herdr-kit handoff: ten agent został przeniesiony z sesji {from_session} do '
                                  '{to_session}; to ta sama rozmowa, kontynuowana w nowym procesie. Powłoki, '
                                  'Monitory i podagenci starego procesu nie przetrwały: odtwórz je z listy w Twojej '
                                  'ostatniej odpowiedzi przed przeniesieniem (albo z sekcji „Zadania w tle” w '
                                  '{state_file}). Adresy innych sesji (SendMessage, uds:/tmp/cc-socks/<pid>.sock) '
                                  'się zmieniły: odśwież je przez ListAgents i nie używaj starych z pliku stanu ani '
                                  'z tej rozmowy. Potem kontynuuj od miejsca, w którym praca się zatrzymała.',
                'handoff.resume_fresh': 'herdr-kit handoff: ten agent przeszedł z sesji {from_session} do '
                                        '{to_session} i startuje bez wcześniejszej rozmowy (nie dało się jej '
                                        'przenieść). Przeczytaj {state_file}, najpierw sekcję „Zadania w tle”, potem '
                                        'kontynuuj od następnego kroku. Adresy innych sesji (SendMessage) się '
                                        'zmieniły: odśwież je przez ListAgents.',
                'handoff.resume_new': 'herdr-kit handoff: ten agent przeszedł z sesji {from_session} do {to_session} '
                                      'i celowo zaczyna nową rozmowę: starej nie wczytujemy ponownie (na tym profilu '
                                      'jej cache jest zimny, a ponowne wczytanie zużyłoby dużą część limitu '
                                      'tygodniowego). Przeczytaj {state_file}: najpierw sekcję „Zadania w tle”, '
                                      'potem „Pierwszy krok po przejściu”, i zacznij od tego kroku. Stara rozmowa '
                                      'leży w {transcript}: przeszukuj ją (grep) tylko wtedy, gdy w pliku stanu '
                                      'brakuje szczegółu, nigdy nie czytaj jej w całości. Adresy innych sesji '
                                      '(SendMessage) się zmieniły: odśwież je przez ListAgents.',
                'handoff.resume_tail': ' Najpierw uruchom CronList: crony sesji mogą wrócić razem z rozmową '
                                       '(--resume). Odtwórz (CronCreate) tylko te crony sesji z tej listy albo z '
                                       'sekcji „Zadania w tle”, których brakuje, bez duplikatów, potem uruchom '
                                       'CronList jeszcze raz i wypisz wynik. Pierwsza linia odpowiedzi: RESUMED '
                                       'id={id}',
                'handoff.wake_skill': 'Uruchom skill {skill}.',
                'restart.age_reason': 'wersja pluginów sprzed {age_days} d',
                'restart.no_transcript': '(nie znaleziono: oprzyj się na pliku stanu)',
                'restart.prepare': 'herdr-kit restart ({why}): za chwilę nowy proces claude w tym panelu, z --resume '
                                   'tej rozmowy. Rozmowa zostanie; podagenci i powłoki w tle zginą, crony sesji mogą '
                                   'nie wrócić. W tej turze, bez nowej pracy:\n'
                                   '1. Zapisz (nadpisz) stan do {state_file} z sekcją „Zadania w tle”: każdy cron '
                                   'sesji (harmonogram, prompt, cel), żeby po wznowieniu go odtworzyć.\n'
                                   '2. Zakończ turę ostatnią linią dokładnie tak:\n'
                                   'READY-FOR-RESTART id={id} state=<pełna ścieżka pliku stanu>\n'
                                   'Jeśli teraz to zły moment, odpowiedz zamiast tego linią DEFER-RESTART id={id} '
                                   'reason=<jedno słowo>.',
                'restart.prepare_fresh': 'herdr-kit restart ({why}): za chwilę nowy proces claude w tym panelu, z '
                                         'nową rozmową, bez historii tej (zmiana modelu albo effortu działa dopiero '
                                         'w nowym procesie, a ponowne czytanie tej rozmowy na zimnym cache '
                                         'kosztowałoby dużą część limitu tygodniowego). Nowa rozmowa zacznie od '
                                         'pliku stanu, więc napisz go dla agenta, który nic o tej rozmowie nie wie. '
                                         'Podagenci, powłoki w tle i crony sesji zginą. W tej turze, bez nowej '
                                         'pracy:\n'
                                         '1. Nadpisz plik stanu {state_file}: cel, co zrobione i w toku, '
                                         'obowiązujące decyzje i ustalenia, ważne ścieżki, gałęzie i sha, sekcja '
                                         '„Zadania w tle” (każdy cron sesji z harmonogramem, promptem i celem, każde '
                                         'zadanie w tle do odtworzenia) i sekcja „Pierwszy krok po restarcie” (jeden '
                                         'konkretny krok na początek i co do niego przeczytać).\n'
                                         '2. Zakończ turę ostatnią linią dokładnie tak:\n'
                                         'READY-FOR-RESTART id={id} state=<pełna ścieżka pliku stanu>\n'
                                         'Jeśli teraz to zły moment, odpowiedz zamiast tego linią DEFER-RESTART '
                                         'id={id} reason=<jedno słowo>.',
                'restart.resume': 'herdr-kit restart: nowy proces claude (--resume) po aktualizacji pluginów. '
                                  'Przeczytaj {state_file}, najpierw sekcję „Zadania w tle”, potem kontynuuj od '
                                  'następnego kroku.',
                'restart.resume_new': 'herdr-kit restart: nowy proces claude z nową rozmową, celowo (starej nie '
                                      'czytamy ponownie). Przeczytaj {state_file}: najpierw sekcję „Zadania w tle”, '
                                      'potem „Pierwszy krok po restarcie”, i zacznij od tego kroku. Stara rozmowa '
                                      'jest w {transcript}: przeszukuj ją (grep) tylko po szczegół, którego brakuje '
                                      'w pliku stanu, nigdy nie czytaj jej całej.',
                'restart.resume_new_tail': ' Najpierw uruchom CronList: nowa rozmowa nie ma cronów sesji. Utwórz '
                                           '(CronCreate) crony z sekcji „Zadania w tle”, bez duplikatów, potem '
                                           'uruchom CronList jeszcze raz i wypisz wynik. Pierwsza linia odpowiedzi: '
                                           'RESUMED id={id} state={state_file}',
                'restart.resume_tail': ' To wznowienie po restarcie procesu (herdr-kit restart). Najpierw uruchom '
                                       'CronList: --resume może przywrócić crony sesji. Odtwórz (CronCreate) tylko '
                                       'te crony z sekcji „Zadania w tle”, których brakuje, bez duplikatów, potem '
                                       'uruchom CronList jeszcze raz i wypisz wynik. Pierwsza linia odpowiedzi: '
                                       'RESUMED id={id} state={state_file}',
                'restart.state_section': 'Zadania w tle'},
 'compact:codex-not-walked': {'prompts': [['s1',
                                           ['agent',
                                            'prompt',
                                            'reviewer',
                                            'herdr-kit compact: your context is 350k; it will be cleared shortly. In '
                                            'this turn, without starting new work:\n'
                                            '1. Write (overwrite) your state to '
                                            '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of '
                                            'the work; what is done and what is in progress; open issues and '
                                            'decisions (with times); the next step; important paths, branches, shas; '
                                            'and a section "Background tasks": every session cron and every '
                                            'background task (shell, subagent, Monitor) with its id, its purpose and '
                                            'what you expect once it has a result.\n'
                                            '2. Choose a mode. mode=clear only when this file alone is enough to '
                                            'continue: you have no session crons or subagents running in the '
                                            'background and you are not waiting for a result that is to come back to '
                                            'this conversation. In every other case mode=compact.\n'
                                            '3. End the turn with this exact last line:\n'
                                            'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the '
                                            'state file>\n'
                                            'If now is a bad moment (e.g. you are waiting for a deployment), reply '
                                            'instead with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> '
                                            'reason=<one word> (at most twice in a row).\n'
                                            'For the future: before a critical step you can hold compact yourself: '
                                            '`hk compact hold --for 30m --reason <word>` (at most 60 min), and after '
                                            'it `hk compact release`.']]],
                              'rows': [[{'action': 'none',
                                         'agent': 'reviewer',
                                         'ctx': 350000,
                                         'ctx_source': None,
                                         'dry_run': False,
                                         'pane': 'w1:p1',
                                         'phase': 'soft',
                                         'reason': 'idle 0 s < 60 s',
                                         'session': 's1',
                                         'status': 'idle'}],
                                       [{'action': 'prepare',
                                         'agent': 'reviewer',
                                         'ctx': 350000,
                                         'ctx_source': None,
                                         'dry_run': False,
                                         'pane': 'w1:p1',
                                         'phase': 'soft',
                                         'reason': 'soft, cache warm',
                                         'session': 's1',
                                         'status': 'idle',
                                         'text': 'herdr-kit compact: your context is 350k; it will be cleared '
                                                 'shortly. In this turn, without starting new work:\n'
                                                 '1. Write (overwrite) your state to '
                                                 '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal '
                                                 'of the work; what is done and what is in progress; open issues and '
                                                 'decisions (with times); the next step; important paths, branches, '
                                                 'shas; and a section "Background tasks": every session cron and '
                                                 'every background task (shell, subagent, Monitor) with its id, its '
                                                 'purpose and what you expect once it has a result.\n'
                                                 '2. Choose a mode. mode=clear only when this file alone is enough '
                                                 'to continue: you have no session crons or subagents running in the '
                                                 'background and you are not waiting for a result that is to come '
                                                 'back to this conversation. In every other case mode=compact.\n'
                                                 '3. End the turn with this exact last line:\n'
                                                 'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of '
                                                 'the state file>\n'
                                                 'If now is a bad moment (e.g. you are waiting for a deployment), '
                                                 'reply instead with the line DEFER-COMPACT id=<ID> for=<minutes, at '
                                                 'most 45> reason=<one word> (at most twice in a row).\n'
                                                 'For the future: before a critical step you can hold compact '
                                                 'yourself: `hk compact hold --for 30m --reason <word>` (at most 60 '
                                                 'min), and after it `hk compact release`.'}]]},
 'compact:cooldown': {'log': [{'action': 'compact',
                               'agent': 'reviewer',
                               'at': '2027-01-15T08:01:01Z',
                               'claude_session': 'sid-1',
                               'ctx_after': None,
                               'ctx_before': 600000,
                               'dry_run': False,
                               'pane': 'w1:p1',
                               'phase': 'hard',
                               'reason': 'hard: cache cold, no prepare turn, compacting anyway',
                               'session': 's1',
                               'text': '/compact'},
                              {'action': 'verified',
                               'agent': 'reviewer',
                               'at': '2027-01-15T08:02:00Z',
                               'claude_session': 'sid-1',
                               'ctx_after': 320000,
                               'ctx_before': 600000,
                               'dry_run': False,
                               'pane': 'w1:p1',
                               'phase': 'hard',
                               'reason': 'compact_boundary in the transcript',
                               'session': 's1'},
                              {'action': 'continue',
                               'agent': 'reviewer',
                               'at': '2027-01-15T08:03:20Z',
                               'claude_session': 'sid-1',
                               'ctx_after': 320000,
                               'ctx_before': 600000,
                               'dry_run': False,
                               'pane': 'w1:p1',
                               'phase': 'hard',
                               'reason': 'after /compact; state '
                                         '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md',
                               'session': 's1',
                               'text': 'herdr-kit compact: context compacted (/compact), not cleared: the summary of '
                                       'this conversation is above. Read , first the section "Background tasks". Run '
                                       'CronList and re-create (CronCreate) only the session crons from that section '
                                       'that are missing, without duplicates, then run CronList again. Then continue '
                                       'from the next step.'},
                              {'action': 'prepare',
                               'agent': 'reviewer',
                               'at': '2027-01-15T08:20:00Z',
                               'claude_session': 'sid-1',
                               'ctx_after': None,
                               'ctx_before': 400000,
                               'dry_run': False,
                               'pane': 'w1:p1',
                               'phase': 'soft',
                               'reason': 'soft, cache warm',
                               'session': 's1',
                               'text': 'herdr-kit compact: your context is 400k; it will be cleared shortly. In this '
                                       'turn, without starting new work:\n'
                                       '1. Write (overwrite) your state to '
                                       '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the '
                                       'work; what is done and what is in progress; open issues and decisions (with '
                                       'times); the next step; important paths, branches, shas; and a section '
                                       '"Background tasks": every session cron and every background task (shell, '
                                       'subagent, Monitor) with its id, its purpose and what you expect once it has '
                                       'a result.\n'
                                       '2. Choose a mode. mode=clear only when this file alone is enough to '
                                       'continue: you have no session crons or subagents running in the background '
                                       'and you are not waiting for a result that is to come back to this '
                                       'conversation. In every other case mode=compact.\n'
                                       '3. End the turn with this exact last line:\n'
                                       'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                       'file>\n'
                                       'If now is a bad moment (e.g. you are waiting for a deployment), reply '
                                       'instead with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> '
                                       'reason=<one word> (at most twice in a row).\n'
                                       'For the future: before a critical step you can hold compact yourself: `hk '
                                       'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                       'compact release`.'}],
                      'prompts': [['s1', ['agent', 'prompt', 'reviewer', '/compact']],
                                  ['s1',
                                   ['agent',
                                    'prompt',
                                    'reviewer',
                                    'herdr-kit compact: context compacted (/compact), not cleared: the summary of '
                                    'this conversation is above. Read , first the section "Background tasks". Run '
                                    'CronList and re-create (CronCreate) only the session crons from that section '
                                    'that are missing, without duplicates, then run CronList again. Then continue '
                                    'from the next step.']],
                                  ['s1',
                                   ['agent',
                                    'prompt',
                                    'reviewer',
                                    'herdr-kit compact: your context is 400k; it will be cleared shortly. In this '
                                    'turn, without starting new work:\n'
                                    '1. Write (overwrite) your state to '
                                    '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; '
                                    'what is done and what is in progress; open issues and decisions (with times); '
                                    'the next step; important paths, branches, shas; and a section "Background '
                                    'tasks": every session cron and every background task (shell, subagent, Monitor) '
                                    'with its id, its purpose and what you expect once it has a result.\n'
                                    '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                    'you have no session crons or subagents running in the background and you are '
                                    'not waiting for a result that is to come back to this conversation. In every '
                                    'other case mode=compact.\n'
                                    '3. End the turn with this exact last line:\n'
                                    'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                    'file>\n'
                                    'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                    'with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one word> '
                                    '(at most twice in a row).\n'
                                    'For the future: before a critical step you can hold compact yourself: `hk '
                                    'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                    'compact release`.']]],
                      'rows': [[{'action': 'none',
                                 'agent': 'reviewer',
                                 'ctx': 600000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': 'hard',
                                 'reason': 'idle 0 s < 60 s',
                                 'session': 's1',
                                 'status': 'idle'}],
                               [{'action': 'compact',
                                 'agent': 'reviewer',
                                 'ctx': 600000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': 'hard',
                                 'reason': 'hard: cache cold, no prepare turn, compacting anyway',
                                 'session': 's1',
                                 'status': 'idle',
                                 'text': '/compact'}],
                               [{'action': 'none',
                                 'agent': 'reviewer',
                                 'ctx': 320000,
                                 'ctx_source': 'verified',
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': '-',
                                 'reason': 'continue after /compact: waiting for idle',
                                 'session': 's1',
                                 'status': 'idle'}],
                               [{'action': 'continue',
                                 'agent': 'reviewer',
                                 'ctx': 330000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': '-',
                                 'reason': 'after /compact',
                                 'session': 's1',
                                 'status': 'idle'}],
                               [{'action': 'none',
                                 'agent': 'reviewer',
                                 'ctx': 330000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': 'soft',
                                 'reason': 'grown too little since the last compact',
                                 'session': 's1',
                                 'status': 'idle'}],
                               [{'action': 'prepare',
                                 'agent': 'reviewer',
                                 'ctx': 400000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': 'soft',
                                 'reason': 'soft, cache warm',
                                 'session': 's1',
                                 'status': 'idle',
                                 'text': 'herdr-kit compact: your context is 400k; it will be cleared shortly. In '
                                         'this turn, without starting new work:\n'
                                         '1. Write (overwrite) your state to '
                                         '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the '
                                         'work; what is done and what is in progress; open issues and decisions '
                                         '(with times); the next step; important paths, branches, shas; and a '
                                         'section "Background tasks": every session cron and every background task '
                                         '(shell, subagent, Monitor) with its id, its purpose and what you expect '
                                         'once it has a result.\n'
                                         '2. Choose a mode. mode=clear only when this file alone is enough to '
                                         'continue: you have no session crons or subagents running in the background '
                                         'and you are not waiting for a result that is to come back to this '
                                         'conversation. In every other case mode=compact.\n'
                                         '3. End the turn with this exact last line:\n'
                                         'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the '
                                         'state file>\n'
                                         'If now is a bad moment (e.g. you are waiting for a deployment), reply '
                                         'instead with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> '
                                         'reason=<one word> (at most twice in a row).\n'
                                         'For the future: before a critical step you can hold compact yourself: `hk '
                                         'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                         'compact release`.'}]],
                      'state': {'s1/w1:p1': {'agent': 'reviewer',
                                             'idle_since': 1800000000.0,
                                             'inflight': None,
                                             'last': {'action': 'prepare',
                                                      'at': 1800001200.0,
                                                      'ctx_after': None,
                                                      'ctx_before': 400000},
                                             'live': {'compact_at': 1800000061.0,
                                                      'request': {'at': 1800001200.0, 'id': '<ID>'}},
                                             'next': 'prepare: soft, cache warm',
                                             'past_sids': [],
                                             'sid': 'sid-1'}}},
 'compact:hard': {'log': [{'action': 'prepare',
                           'agent': 'reviewer',
                           'at': '2027-01-15T08:00:00Z',
                           'claude_session': 'sid-1',
                           'ctx_after': None,
                           'ctx_before': 700000,
                           'dry_run': False,
                           'pane': 'w1:p1',
                           'phase': 'hard',
                           'reason': 'hard while working (queued)',
                           'session': 's1',
                           'text': 'herdr-kit compact: your context is 700k; it will be cleared shortly. In this '
                                   'turn, without starting new work:\n'
                                   '1. Write (overwrite) your state to '
                                   '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; '
                                   'what is done and what is in progress; open issues and decisions (with times); '
                                   'the next step; important paths, branches, shas; and a section "Background '
                                   'tasks": every session cron and every background task (shell, subagent, Monitor) '
                                   'with its id, its purpose and what you expect once it has a result.\n'
                                   '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                   'you have no session crons or subagents running in the background and you are not '
                                   'waiting for a result that is to come back to this conversation. In every other '
                                   'case mode=compact.\n'
                                   '3. End the turn with this exact last line:\n'
                                   'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                   'file>\n'
                                   'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                   'with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one word> '
                                   '(at most twice in a row).\n'
                                   'For the future: before a critical step you can hold compact yourself: `hk '
                                   'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                   'compact release`.'},
                          {'action': 'compact',
                           'agent': 'reviewer',
                           'at': '2027-01-15T08:00:56Z',
                           'claude_session': 'sid-1',
                           'ctx_after': None,
                           'ctx_before': 700000,
                           'dry_run': False,
                           'pane': 'w1:p1',
                           'phase': 'hard',
                           'reason': 'READY mode=compact (state file missing, compacting)',
                           'session': 's1',
                           'text': '/compact'}],
                  'prompts': [['s1',
                               ['agent',
                                'prompt',
                                'reviewer',
                                'herdr-kit compact: your context is 700k; it will be cleared shortly. In this turn, '
                                'without starting new work:\n'
                                '1. Write (overwrite) your state to '
                                '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; what '
                                'is done and what is in progress; open issues and decisions (with times); the next '
                                'step; important paths, branches, shas; and a section "Background tasks": every '
                                'session cron and every background task (shell, subagent, Monitor) with its id, its '
                                'purpose and what you expect once it has a result.\n'
                                '2. Choose a mode. mode=clear only when this file alone is enough to continue: you '
                                'have no session crons or subagents running in the background and you are not '
                                'waiting for a result that is to come back to this conversation. In every other case '
                                'mode=compact.\n'
                                '3. End the turn with this exact last line:\n'
                                'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state file>\n'
                                'If now is a bad moment (e.g. you are waiting for a deployment), reply instead with '
                                'the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one word> (at most '
                                'twice in a row).\n'
                                'For the future: before a critical step you can hold compact yourself: `hk compact '
                                'hold --for 30m --reason <word>` (at most 60 min), and after it `hk compact '
                                'release`.']],
                              ['s1', ['agent', 'prompt', 'reviewer', '/compact']]],
                  'rows': [[{'action': 'prepare',
                             'agent': 'reviewer',
                             'ctx': 700000,
                             'ctx_source': None,
                             'dry_run': False,
                             'pane': 'w1:p1',
                             'phase': 'hard',
                             'reason': 'hard while working (queued)',
                             'session': 's1',
                             'status': 'working',
                             'text': 'herdr-kit compact: your context is 700k; it will be cleared shortly. In this '
                                     'turn, without starting new work:\n'
                                     '1. Write (overwrite) your state to '
                                     '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; '
                                     'what is done and what is in progress; open issues and decisions (with times); '
                                     'the next step; important paths, branches, shas; and a section "Background '
                                     'tasks": every session cron and every background task (shell, subagent, '
                                     'Monitor) with its id, its purpose and what you expect once it has a result.\n'
                                     '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                     'you have no session crons or subagents running in the background and you are '
                                     'not waiting for a result that is to come back to this conversation. In every '
                                     'other case mode=compact.\n'
                                     '3. End the turn with this exact last line:\n'
                                     'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                     'file>\n'
                                     'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                     'with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one '
                                     'word> (at most twice in a row).\n'
                                     'For the future: before a critical step you can hold compact yourself: `hk '
                                     'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                     'compact release`.'}],
                           [{'action': 'none',
                             'agent': 'reviewer',
                             'ctx': 700000,
                             'ctx_source': None,
                             'dry_run': False,
                             'pane': 'w1:p1',
                             'phase': 'hard',
                             'reason': 'working; hard request open, acting at the next idle moment',
                             'session': 's1',
                             'status': 'working'}],
                           [{'action': 'none',
                             'agent': 'reviewer',
                             'ctx': 700000,
                             'ctx_source': None,
                             'dry_run': False,
                             'pane': 'w1:p1',
                             'phase': 'hard',
                             'reason': 'idle 0 s < 10 s',
                             'session': 's1',
                             'status': 'idle'}],
                           [{'action': 'compact',
                             'agent': 'reviewer',
                             'ctx': 700000,
                             'ctx_source': None,
                             'dry_run': False,
                             'pane': 'w1:p1',
                             'phase': 'hard',
                             'reason': 'READY mode=compact (state file missing, compacting)',
                             'session': 's1',
                             'status': 'idle',
                             'text': '/compact'}]],
                  'state': {'s1/w1:p1': {'agent': 'reviewer',
                                         'idle_since': 1800000045.0,
                                         'inflight': {'agent': 'reviewer',
                                                      'at': 1800000056.0,
                                                      'claude_dir': '<HOME>/.claude_x',
                                                      'ctx_before': 700000,
                                                      'kind': 'compact',
                                                      'pane': 'w1:p1',
                                                      'phase': 'hard',
                                                      'session': 's1',
                                                      'sid': 'sid-1',
                                                      'values': {'agent': 'reviewer',
                                                                 'ctx': '700k',
                                                                 'id': '<ID>',
                                                                 'pool': 'default',
                                                                 'project': 'rk',
                                                                 'session': 's1',
                                                                 'state_file': '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md',
                                                                 'state_file_latest': '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md'}},
                                         'last': {'action': 'compact',
                                                  'at': 1800000056.0,
                                                  'ctx_after': None,
                                                  'ctx_before': 700000},
                                         'live': {'compact_at': 1800000056.0},
                                         'next': 'compact: READY mode=compact (state file missing, compacting)',
                                         'past_sids': [],
                                         'sid': 'sid-1'}}},
 'compact:ready': {'log': [{'action': 'prepare',
                            'agent': 'reviewer',
                            'at': '2027-01-15T08:01:01Z',
                            'claude_session': 'sid-1',
                            'ctx_after': None,
                            'ctx_before': 350000,
                            'dry_run': False,
                            'pane': 'w1:p1',
                            'phase': 'soft',
                            'reason': 'soft, cache warm',
                            'session': 's1',
                            'text': 'herdr-kit compact: your context is 350k; it will be cleared shortly. In this '
                                    'turn, without starting new work:\n'
                                    '1. Write (overwrite) your state to '
                                    '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; '
                                    'what is done and what is in progress; open issues and decisions (with times); '
                                    'the next step; important paths, branches, shas; and a section "Background '
                                    'tasks": every session cron and every background task (shell, subagent, Monitor) '
                                    'with its id, its purpose and what you expect once it has a result.\n'
                                    '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                    'you have no session crons or subagents running in the background and you are '
                                    'not waiting for a result that is to come back to this conversation. In every '
                                    'other case mode=compact.\n'
                                    '3. End the turn with this exact last line:\n'
                                    'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                    'file>\n'
                                    'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                    'with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one word> '
                                    '(at most twice in a row).\n'
                                    'For the future: before a critical step you can hold compact yourself: `hk '
                                    'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                    'compact release`.'},
                           {'action': 'clear',
                            'agent': 'reviewer',
                            'at': '2027-01-15T08:01:20Z',
                            'claude_session': 'sid-1',
                            'ctx_after': None,
                            'ctx_before': 350000,
                            'dry_run': False,
                            'pane': 'w1:p1',
                            'phase': 'soft',
                            'reason': 'READY mode=clear, state '
                                      '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md',
                            'session': 's1',
                            'text': '/clear'},
                           {'action': 'resume',
                            'agent': 'reviewer',
                            'at': '2027-01-15T08:01:30Z',
                            'claude_session': 'sid-2',
                            'ctx_after': None,
                            'ctx_before': 350000,
                            'dry_run': False,
                            'pane': 'w1:p1',
                            'phase': 'soft',
                            'reason': 'after /clear; state <HOME>/.local/state/herdr-kit/compact/state/reviewer.md',
                            'session': 's1',
                            'text': 'herdr-kit compact: context cleared (/clear). Read '
                                    '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md, first the section '
                                    '"Background tasks" (results of those tasks may arrive in this conversation), '
                                    'then continue from the next step. First line of your reply: RESUMED id=<ID> '
                                    'state=<HOME>/.local/state/herdr-kit/compact/state/reviewer.md'},
                           {'action': 'cleared',
                            'agent': 'reviewer',
                            'at': '2027-01-15T08:01:40Z',
                            'claude_session': 'sid-1',
                            'ctx_after': 42000,
                            'ctx_before': 350000,
                            'dry_run': False,
                            'pane': 'w1:p1',
                            'phase': 'soft',
                            'reason': 'RESUMED id=<ID> after /clear',
                            'session': 's1'}],
                   'prompts': [['s1',
                                ['agent',
                                 'prompt',
                                 'reviewer',
                                 'herdr-kit compact: your context is 350k; it will be cleared shortly. In this turn, '
                                 'without starting new work:\n'
                                 '1. Write (overwrite) your state to '
                                 '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; '
                                 'what is done and what is in progress; open issues and decisions (with times); the '
                                 'next step; important paths, branches, shas; and a section "Background tasks": '
                                 'every session cron and every background task (shell, subagent, Monitor) with its '
                                 'id, its purpose and what you expect once it has a result.\n'
                                 '2. Choose a mode. mode=clear only when this file alone is enough to continue: you '
                                 'have no session crons or subagents running in the background and you are not '
                                 'waiting for a result that is to come back to this conversation. In every other '
                                 'case mode=compact.\n'
                                 '3. End the turn with this exact last line:\n'
                                 'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                 'file>\n'
                                 'If now is a bad moment (e.g. you are waiting for a deployment), reply instead with '
                                 'the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one word> (at '
                                 'most twice in a row).\n'
                                 'For the future: before a critical step you can hold compact yourself: `hk compact '
                                 'hold --for 30m --reason <word>` (at most 60 min), and after it `hk compact '
                                 'release`.']],
                               ['s1', ['agent', 'prompt', 'reviewer', '/clear']],
                               ['s1',
                                ['agent',
                                 'prompt',
                                 'reviewer',
                                 'herdr-kit compact: context cleared (/clear). Read '
                                 '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md, first the section '
                                 '"Background tasks" (results of those tasks may arrive in this conversation), then '
                                 'continue from the next step. First line of your reply: RESUMED id=<ID> '
                                 'state=<HOME>/.local/state/herdr-kit/compact/state/reviewer.md']]],
                   'rows': [[{'action': 'none',
                              'agent': 'reviewer',
                              'ctx': 350000,
                              'ctx_source': None,
                              'dry_run': False,
                              'pane': 'w1:p1',
                              'phase': 'soft',
                              'reason': 'idle 0 s < 60 s',
                              'session': 's1',
                              'status': 'idle'}],
                            [{'action': 'prepare',
                              'agent': 'reviewer',
                              'ctx': 350000,
                              'ctx_source': None,
                              'dry_run': False,
                              'pane': 'w1:p1',
                              'phase': 'soft',
                              'reason': 'soft, cache warm',
                              'session': 's1',
                              'status': 'idle',
                              'text': 'herdr-kit compact: your context is 350k; it will be cleared shortly. In this '
                                      'turn, without starting new work:\n'
                                      '1. Write (overwrite) your state to '
                                      '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the '
                                      'work; what is done and what is in progress; open issues and decisions (with '
                                      'times); the next step; important paths, branches, shas; and a section '
                                      '"Background tasks": every session cron and every background task (shell, '
                                      'subagent, Monitor) with its id, its purpose and what you expect once it has a '
                                      'result.\n'
                                      '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                      'you have no session crons or subagents running in the background and you are '
                                      'not waiting for a result that is to come back to this conversation. In every '
                                      'other case mode=compact.\n'
                                      '3. End the turn with this exact last line:\n'
                                      'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                      'file>\n'
                                      'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                      'with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one '
                                      'word> (at most twice in a row).\n'
                                      'For the future: before a critical step you can hold compact yourself: `hk '
                                      'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                      'compact release`.'}],
                            [{'action': 'clear',
                              'agent': 'reviewer',
                              'ctx': 350000,
                              'ctx_source': 'record-stale-unverified',
                              'dry_run': False,
                              'pane': 'w1:p1',
                              'phase': 'soft',
                              'reason': 'READY mode=clear, state '
                                        '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md',
                              'session': 's1',
                              'status': 'idle',
                              'text': '/clear'}],
                            [{'action': 'resume',
                              'agent': 'reviewer',
                              'ctx': None,
                              'dry_run': False,
                              'pane': 'w1:p1',
                              'phase': '-',
                              'reason': 'after /clear',
                              'session': 's1',
                              'status': 'idle'}],
                            [{'action': 'none',
                              'agent': 'reviewer',
                              'ctx': 42000,
                              'ctx_source': None,
                              'dry_run': False,
                              'pane': 'w1:p1',
                              'phase': '-',
                              'reason': '',
                              'session': 's1',
                              'status': 'idle'}]],
                   'state': {'s1/w1:p1': {'agent': 'reviewer',
                                          'idle_since': 1800000000.0,
                                          'inflight': None,
                                          'last': {'action': 'cleared',
                                                   'at': 1800000100.0,
                                                   'ctx_after': 42000,
                                                   'ctx_before': 350000},
                                          'live': {'compact_at': 1800000080.0},
                                          'next': '',
                                          'past_sids': ['sid-1'],
                                          'sid': 'sid-2'}}},
 'compact:section': {'allow_clear': True,
                     'busy_max_minutes': 180,
                     'continue_after_compact': True,
                     'continue_template': 'herdr-kit compact: context compacted (/compact), not cleared: the summary '
                                          'of this conversation is above. Read {state_file_latest}, first the '
                                          'section "Background tasks". Run CronList and re-create (CronCreate) only '
                                          'the session crons from that section that are missing, without duplicates, '
                                          'then run CronList again. Then continue from the next step.',
                     'cooldown_minutes': 30,
                     'dry_run': True,
                     'enabled': True,
                     'exclude': False,
                     'focus_idle_minutes': 0,
                     'focus_template': '',
                     'halt_file': '<HOME>/.local/state/herdr-kit/compact/HALT',
                     'hard_threshold': '80%',
                     'interval': 15,
                     'min_idle_seconds': 120,
                     'prepare_template': 'herdr-kit compact: your context is {ctx}; it will be cleared shortly. In '
                                         'this turn, without starting new work:\n'
                                         '1. Write (overwrite) your state to {state_file}: the goal of the work; '
                                         'what is done and what is in progress; open issues and decisions (with '
                                         'times); the next step; important paths, branches, shas; and a section '
                                         '"Background tasks": every session cron and every background task (shell, '
                                         'subagent, Monitor) with its id, its purpose and what you expect once it '
                                         'has a result.\n'
                                         '2. Choose a mode. mode=clear only when this file alone is enough to '
                                         'continue: you have no session crons or subagents running in the background '
                                         'and you are not waiting for a result that is to come back to this '
                                         'conversation. In every other case mode=compact.\n'
                                         '3. End the turn with this exact last line:\n'
                                         'READY-FOR-COMPACT id={id} mode=<clear|compact> state=<full path of the '
                                         'state file>\n'
                                         'If now is a bad moment (e.g. you are waiting for a deployment), reply '
                                         'instead with the line DEFER-COMPACT id={id} for=<minutes, at most 45> '
                                         'reason=<one word> (at most twice in a row).\n'
                                         'For the future: before a critical step you can hold compact yourself: `hk '
                                         'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                         'compact release`.',
                     'prepare_timeout_minutes': 15,
                     'prewarm_minutes': 10,
                     'restart_min_idle_minutes': 15,
                     'restart_precheck': '',
                     'restart_precheck_required': [],
                     'resume_template': 'herdr-kit compact: context cleared (/clear). Read {state_file}, first the '
                                        'section "Background tasks" (results of those tasks may arrive in this '
                                        'conversation), then continue from the next step. First line of your reply: '
                                        'RESUMED id={id} state={state_file}',
                     'rules': [{'agents': ['reviewer'], 'allow_clear': False, 'soft_threshold': 200000}],
                     'size_source': 'record_or_transcript',
                     'skip_focused': True,
                     'soft_threshold': 300000,
                     'state_file': '',
                     'state_max_age_minutes': 20,
                     'verify_minutes': 10,
                     'window_tokens': 1000000},
 'compact:soft': {'log': [{'action': 'prepare',
                           'agent': 'reviewer',
                           'at': '2027-01-15T08:01:01Z',
                           'claude_session': 'sid-1',
                           'ctx_after': None,
                           'ctx_before': 350000,
                           'dry_run': False,
                           'pane': 'w1:p1',
                           'phase': 'soft',
                           'reason': 'soft, cache warm',
                           'session': 's1',
                           'text': 'herdr-kit compact: your context is 350k; it will be cleared shortly. In this '
                                   'turn, without starting new work:\n'
                                   '1. Write (overwrite) your state to '
                                   '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; '
                                   'what is done and what is in progress; open issues and decisions (with times); '
                                   'the next step; important paths, branches, shas; and a section "Background '
                                   'tasks": every session cron and every background task (shell, subagent, Monitor) '
                                   'with its id, its purpose and what you expect once it has a result.\n'
                                   '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                   'you have no session crons or subagents running in the background and you are not '
                                   'waiting for a result that is to come back to this conversation. In every other '
                                   'case mode=compact.\n'
                                   '3. End the turn with this exact last line:\n'
                                   'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                   'file>\n'
                                   'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                   'with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one word> '
                                   '(at most twice in a row).\n'
                                   'For the future: before a critical step you can hold compact yourself: `hk '
                                   'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                   'compact release`.'}],
                  'prompts': [['s1',
                               ['agent',
                                'prompt',
                                'reviewer',
                                'herdr-kit compact: your context is 350k; it will be cleared shortly. In this turn, '
                                'without starting new work:\n'
                                '1. Write (overwrite) your state to '
                                '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; what '
                                'is done and what is in progress; open issues and decisions (with times); the next '
                                'step; important paths, branches, shas; and a section "Background tasks": every '
                                'session cron and every background task (shell, subagent, Monitor) with its id, its '
                                'purpose and what you expect once it has a result.\n'
                                '2. Choose a mode. mode=clear only when this file alone is enough to continue: you '
                                'have no session crons or subagents running in the background and you are not '
                                'waiting for a result that is to come back to this conversation. In every other case '
                                'mode=compact.\n'
                                '3. End the turn with this exact last line:\n'
                                'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state file>\n'
                                'If now is a bad moment (e.g. you are waiting for a deployment), reply instead with '
                                'the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one word> (at most '
                                'twice in a row).\n'
                                'For the future: before a critical step you can hold compact yourself: `hk compact '
                                'hold --for 30m --reason <word>` (at most 60 min), and after it `hk compact '
                                'release`.']]],
                  'rows': [[{'action': 'none',
                             'agent': 'reviewer',
                             'ctx': 350000,
                             'ctx_source': None,
                             'dry_run': False,
                             'pane': 'w1:p1',
                             'phase': 'soft',
                             'reason': 'idle 0 s < 60 s',
                             'session': 's1',
                             'status': 'idle'}],
                           [{'action': 'prepare',
                             'agent': 'reviewer',
                             'ctx': 350000,
                             'ctx_source': None,
                             'dry_run': False,
                             'pane': 'w1:p1',
                             'phase': 'soft',
                             'reason': 'soft, cache warm',
                             'session': 's1',
                             'status': 'idle',
                             'text': 'herdr-kit compact: your context is 350k; it will be cleared shortly. In this '
                                     'turn, without starting new work:\n'
                                     '1. Write (overwrite) your state to '
                                     '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md: the goal of the work; '
                                     'what is done and what is in progress; open issues and decisions (with times); '
                                     'the next step; important paths, branches, shas; and a section "Background '
                                     'tasks": every session cron and every background task (shell, subagent, '
                                     'Monitor) with its id, its purpose and what you expect once it has a result.\n'
                                     '2. Choose a mode. mode=clear only when this file alone is enough to continue: '
                                     'you have no session crons or subagents running in the background and you are '
                                     'not waiting for a result that is to come back to this conversation. In every '
                                     'other case mode=compact.\n'
                                     '3. End the turn with this exact last line:\n'
                                     'READY-FOR-COMPACT id=<ID> mode=<clear|compact> state=<full path of the state '
                                     'file>\n'
                                     'If now is a bad moment (e.g. you are waiting for a deployment), reply instead '
                                     'with the line DEFER-COMPACT id=<ID> for=<minutes, at most 45> reason=<one '
                                     'word> (at most twice in a row).\n'
                                     'For the future: before a critical step you can hold compact yourself: `hk '
                                     'compact hold --for 30m --reason <word>` (at most 60 min), and after it `hk '
                                     'compact release`.'}],
                           [{'action': 'none',
                             'agent': 'reviewer',
                             'ctx': 350000,
                             'ctx_source': None,
                             'dry_run': False,
                             'pane': 'w1:p1',
                             'phase': 'soft',
                             'reason': 'waiting for READY until 08:16',
                             'session': 's1',
                             'status': 'idle'}]],
                  'state': {'s1/w1:p1': {'agent': 'reviewer',
                                         'idle_since': 1800000000.0,
                                         'last': {'action': 'prepare',
                                                  'at': 1800000061.0,
                                                  'ctx_after': None,
                                                  'ctx_before': 350000},
                                         'live': {'request': {'at': 1800000061.0, 'id': '<ID>'}},
                                         'next': 'waiting for READY until 08:16',
                                         'past_sids': [],
                                         'sid': 'sid-1'}}},
 'compact:verified': {'log': [{'action': 'compact',
                               'agent': 'reviewer',
                               'at': '2027-01-15T08:01:01Z',
                               'claude_session': 'sid-1',
                               'ctx_after': None,
                               'ctx_before': 600000,
                               'dry_run': False,
                               'pane': 'w1:p1',
                               'phase': 'hard',
                               'reason': 'hard: cache cold, no prepare turn, compacting anyway',
                               'session': 's1',
                               'text': '/compact'},
                              {'action': 'verified',
                               'agent': 'reviewer',
                               'at': '2027-01-15T08:02:00Z',
                               'claude_session': 'sid-1',
                               'ctx_after': 15000,
                               'ctx_before': 600000,
                               'dry_run': False,
                               'pane': 'w1:p1',
                               'phase': 'hard',
                               'reason': 'compact_boundary in the transcript',
                               'session': 's1'}],
                      'prompts': [['s1', ['agent', 'prompt', 'reviewer', '/compact']]],
                      'rows': [[{'action': 'none',
                                 'agent': 'reviewer',
                                 'ctx': 600000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': 'hard',
                                 'reason': 'idle 0 s < 60 s',
                                 'session': 's1',
                                 'status': 'idle'}],
                               [{'action': 'compact',
                                 'agent': 'reviewer',
                                 'ctx': 600000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': 'hard',
                                 'reason': 'hard: cache cold, no prepare turn, compacting anyway',
                                 'session': 's1',
                                 'status': 'idle',
                                 'text': '/compact'}],
                               [{'action': 'none',
                                 'agent': 'reviewer',
                                 'ctx': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': '-',
                                 'reason': 'compact in flight, waiting for proof',
                                 'session': 's1',
                                 'status': 'idle'}],
                               [{'action': 'none',
                                 'agent': 'reviewer',
                                 'ctx': 15000,
                                 'ctx_source': 'verified',
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': '-',
                                 'reason': 'continue after /compact: waiting for idle',
                                 'session': 's1',
                                 'status': 'idle'}]],
                      'state': {'s1/w1:p1': {'agent': 'reviewer',
                                             'continue': {'at': 1800000120.0,
                                                          'claude_dir': '<HOME>/.claude_x',
                                                          'ctx_after': 15000,
                                                          'ctx_before': 600000,
                                                          'phase': 'hard',
                                                          'sent_at': 1800000061.0,
                                                          'values': {'agent': 'reviewer',
                                                                     'ctx': '600k',
                                                                     'id': '',
                                                                     'pool': 'default',
                                                                     'project': 'rk',
                                                                     'session': 's1',
                                                                     'state_file': '<HOME>/.local/state/herdr-kit/compact/state/reviewer.md',
                                                                     'state_file_latest': ''}},
                                             'idle_since': 1800000000.0,
                                             'inflight': None,
                                             'last': {'action': 'verified',
                                                      'at': 1800000120.0,
                                                      'ctx_after': 15000,
                                                      'ctx_before': 600000},
                                             'live': {'compact_at': 1800000061.0},
                                             'next': 'continue after /compact: waiting for idle',
                                             'past_sids': [],
                                             'sid': 'sid-1'}}},
 'handoff:plan': {'both': {'conditions': {},
                           'from': 's1',
                           'layout': None,
                           'left': [{'agent': 'sandbox',
                                     'pane': 'w2:p1',
                                     'pinned': 'pinned: codex has no state-file move',
                                     'status': 'idle'}],
                           'move': [{'agent': 'reviewer',
                                     'caller': False,
                                     'cdir': '<HOME>/.claude-work',
                                     'cwd': '<HOME>/api-main',
                                     'pane': 'w1:p1',
                                     'project': 'api-main',
                                     'sid': 'sid-reviewer',
                                     'status': 'idle'}],
                           'notes': [],
                           'pinned': {'sandbox': ['pinned: codex has no state-file move']},
                           'refusals': [],
                           'refused': {},
                           'to': 's2'},
                  'claude-only': {'conditions': {},
                                  'from': 's1',
                                  'layout': None,
                                  'left': [{'agent': 'sandbox', 'pane': 'w2:p1', 'status': 'idle'}],
                                  'move': [{'agent': 'reviewer',
                                            'caller': False,
                                            'cdir': '<HOME>/.claude-work',
                                            'cwd': '<HOME>/api-main',
                                            'pane': 'w1:p1',
                                            'project': 'api-main',
                                            'sid': 'sid-reviewer',
                                            'status': 'idle'}],
                                  'notes': [],
                                  'refusals': [],
                                  'refused': {},
                                  'to': 's2'}},
 'restart:claude': {'dry-run': {'calls': [],
                                'log': [],
                                'ok': True,
                                'out': 's1/release-bot: restart (plugin version 8.0 d old; resume); in /p; launch: '
                                       'claude -n Release-Bot --model opus --resume sid1\n'},
                    'run': {'calls': [['s1',
                                       ['agent',
                                        'prompt',
                                        'release-bot',
                                        'herdr-kit restart (plugin version 8.0 d old): a new claude process is about '
                                        'to start in this pane, with --resume of this conversation. The conversation '
                                        'stays; background subagents and shells will stop, session crons may not '
                                        'come back. In this turn, without starting new work:\n'
                                        '1. Write (overwrite) your state to '
                                        '<HOME>/.local/state/herdr-kit/compact/state/release-bot.md with a section '
                                        '"Background tasks": every session cron (schedule, prompt, purpose), so that '
                                        'you can re-create it after the resume.\n'
                                        '2. End the turn with this exact last line:\n'
                                        'READY-FOR-RESTART id=<ID> state=<full path of the state file>\n'
                                        'If now is a bad moment, reply instead with the line DEFER-RESTART id=<ID> '
                                        'reason=<one word>.\n'
                                        'Before the READY line, run CronList (also when you have no session crons): '
                                        'herdr-kit reads its result to check your session crons in the new '
                                        'process.']],
                                      ['s1', ['agent', 'prompt', 'release-bot', '/exit']],
                                      ['s1',
                                       ['agent',
                                        'start',
                                        'release-bot',
                                        '--kind',
                                        'claude',
                                        '--pane',
                                        'w1:p1',
                                        '--timeout',
                                        '90000',
                                        '--',
                                        '-n',
                                        'Release-Bot',
                                        '--model',
                                        'opus',
                                        '--resume',
                                        'sid1']],
                                      ['s1',
                                       ['agent',
                                        'prompt',
                                        'release-bot',
                                        'herdr-kit restart: a new claude process (--resume) after a plugin update. '
                                        'Read <HOME>/state.md, first the section "Background tasks", then continue '
                                        'from the next step. This is a resume after a process restart (herdr-kit '
                                        'restart). First run CronList: --resume may bring session crons back. '
                                        'Re-create (CronCreate) only the crons from the section "Background tasks" '
                                        'that are missing, without duplicates, then run CronList again and print the '
                                        'result. First line of your reply: RESUMED id=<ID> state=<HOME>/state.md']]],
                            'log': [['restart_prepare',
                                     'restart',
                                     'id <ID>; plugin version 8.0 d old; resume; cwd /p; claude -n Release-Bot '
                                     '--model opus --resume sid1 (herdr-kit TEST)'],
                                    ['restart_crons',
                                     'restart',
                                     'no CronList after the prepare prompt: session crons not checked (herdr-kit '
                                     'TEST)'],
                                    ['restart_exit', 'restart', 'id <ID> (herdr-kit TEST)'],
                                    ['restarted',
                                     'restart',
                                     'id <ID>; resumed in <HOME>/.claude-work; drift current (herdr-kit TEST)']],
                            'ok': True,
                            'out': 's1/release-bot: restart (plugin version 8.0 d old; resume); in /p; launch: '
                                   'claude -n Release-Bot --model opus --resume sid1\n'
                                   's1/release-bot: id <ID>; resumed in <HOME>/.claude-work; drift current; session '
                                   'crons unknown (no CronList before /exit)\n'}},
 'switch:decide': {'limit': {'decision': {'blocked': None,
                                          'blocked_code': None,
                                          'candidates': [{'dropped': None,
                                                          'estimate': 40,
                                                          'profile': 'claude_spare',
                                                          'resets_at': 1800259200.0,
                                                          'session': 's2',
                                                          'state': 'fresh'}],
                                          'next': 's2',
                                          'probe': [],
                                          'source': 's1',
                                          'target': 's2',
                                          'trigger': {'age': 60,
                                                      'pct': 99,
                                                      'profile': 'claude_work',
                                                      'session': 's1'},
                                          'via': 'algorithm',
                                          'why': ''},
                             'text': 's1 at 99% measured 1 min ago; candidates: s2: 40% fresh, resets in 72 h'},
                   'no-figure': {'decision': {'blocked': None,
                                              'blocked_code': None,
                                              'candidates': [{'dropped': None,
                                                              'estimate': None,
                                                              'profile': 'claude_spare',
                                                              'resets_at': None,
                                                              'session': 's2',
                                                              'state': 'none'}],
                                              'next': 's2',
                                              'probe': ['s2'],
                                              'source': 's1',
                                              'target': 's2',
                                              'trigger': {'age': 60,
                                                          'pct': 99,
                                                          'profile': 'claude_work',
                                                          'session': 's1'},
                                              'via': 'algorithm',
                                              'why': ''},
                                 'text': 's1 at 99% measured 1 min ago; candidates: s2: none'},
                   'occupied': {'decision': {'blocked': 'no candidate: every other session is dropped',
                                             'blocked_code': 'no_candidate',
                                             'candidates': [{'dropped': 'running with agents',
                                                             'estimate': 40,
                                                             'profile': 'claude_spare',
                                                             'resets_at': 1800259200.0,
                                                             'session': 's2',
                                                             'state': 'fresh'}],
                                             'next': None,
                                             'probe': [],
                                             'source': 's1',
                                             'target': None,
                                             'trigger': {'age': 60,
                                                         'pct': 99,
                                                         'profile': 'claude_work',
                                                         'session': 's1'},
                                             'via': None,
                                             'why': ''},
                                'text': 's1 at 99% measured 1 min ago; candidates: s2: 40% fresh, resets in 72 h '
                                        '(dropped: running with agents)'},
                   'quiet': {'decision': {'blocked': None,
                                          'blocked_code': None,
                                          'candidates': [{'dropped': None,
                                                          'estimate': 40,
                                                          'profile': 'claude_spare',
                                                          'resets_at': 1800259200.0,
                                                          'session': 's2',
                                                          'state': 'fresh'}],
                                          'next': 's2',
                                          'probe': [],
                                          'source': 's1',
                                          'target': None,
                                          'trigger': None,
                                          'via': 'algorithm',
                                          'why': 's1: 50%, below 99%'},
                             'text': 'no trigger (s1: 50%, below 99%); candidates: s2: 40% fresh, resets in 72 h'}}}
# GOLDEN-END


def same(name, actual):
    """The one comparison; a capture run replaces it by a recorder. (Not `golden_tools.same`: that one reads the
    `golden_tools.GOLDENS` of whichever golden module was imported last, and two modules cannot share it.)"""
    assert actual == GOLDENS[name], name


def kept(name, actual):
    """Every key of the golden `name` is in `actual` with the same value; a key that `actual` has more is a new one (a new
    catalog id or config key may be added, an old one never changes). A capture run replaces it by a recorder."""
    golden = GOLDENS[name]
    assert golden, name
    assert {k: actual.get(k) for k in golden} == golden, name


# --- the site: one tmp dir that holds HOME, the config and the stub's Herdr ----------------------------------------

class Site:
    """HOME, the four XDG dirs and the stub of Herdr pointed at one dir, which may be any."""

    def __init__(self, home, monkeypatch):
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        for k, v in {"HOME": home, "XDG_CONFIG_HOME": home / ".config", "XDG_CACHE_HOME": home / ".cache",
                     "XDG_STATE_HOME": home / ".local" / "state", "XDG_DATA_HOME": home / ".local" / "share",
                     "HERDR_BIN_PATH": ROOT / "tests" / "fake_herdr.py", "FAKE_HERDR_STATE": home / "herdr-state.json",
                     "FAKE_HERDR_LOG": home / "herdr-calls.log"}.items():
            monkeypatch.setenv(k, str(v))
        (home / "herdr-state.json").write_text(json.dumps({"sessions": {}}))
        (home / "herdr-calls.log").write_text("")

    def write_config(self, text):
        p = self.home / ".config" / "herdr-kit" / "config.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def herdr(self, data):
        (self.home / "herdr-state.json").write_text(json.dumps(data))

    def calls(self):
        return [[c["session"], c["args"]] for c in map(json.loads, (self.home / "herdr-calls.log").read_text().splitlines())]

    def n(self, value):
        return normalise(value, self.home)


@pytest.fixture
def site(home, monkeypatch):
    return Site(home, monkeypatch)


# Two sessions of two profiles; a Claude project `api-main` (agents reviewer and release-bot) and a Codex project
# `sandbox`.
CONFIG = '''
{top}
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-work" }}
projects = ["*"]
[[session]]
name = "s2"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-spare" }}
projects = ["*"]
[[project]]
name = "api-main"
path = "{home}/api-main"
agents = ["reviewer", "release-bot"]
[[project]]
name = "sandbox"
path = "{home}/sandbox"
agent = "codex"
'''


def load(site, top=""):
    for n in ("api-main", "sandbox", ".claude-work", ".claude-spare"):
        (site.home / n).mkdir(exist_ok=True)
    site.write_config(CONFIG.format(home=site.home, top=top))
    return config.load()


@contextlib.contextmanager
def utc_time():
    """TZ=UTC for the body; afterwards the variable is back and `time.tzset()` has run again (the C library keeps its
    zone until then, so a later test would see UTC in `time.tzname`)."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()


@pytest.fixture
def utc():
    with utc_time():
        yield


# --- handoff.plan -----------------------------------------------------------------------------------------------------

def handoff_plan(site, monkeypatch, agents=None):
    """The plan of s1 -> s2 with a Claude agent and a Codex agent in s1, as the daemon's caller would see it."""
    cfg = load(site)
    rows = [{"name": "reviewer", "agent": "claude", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
             "agent_session": {"value": "sid-reviewer"}, "cwd": f"{site.home}/api-main"},
            {"name": "sandbox", "agent": "codex", "pane_id": "w2:p1", "workspace_id": "w2", "agent_status": "idle",
             "cwd": f"{site.home}/sandbox"}]
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [], "agents": rows},
                             "s2": {"running": False, "workspaces": [], "agents": []}}})
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [])
    monkeypatch.setattr(switch, "handoff_running", lambda *a, **k: False)
    monkeypatch.setattr(compact, "alarm", lambda s, text: None)
    p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), agents, now=NOW, here=(None, None))
    return site.n({k: p[k] for k in sorted(p)})


# --- the length of the tmp dir ---------------------------------------------------------------------------------------

def test_the_goldens_do_not_depend_on_the_length_of_the_tmp_dir(tmp_path, home, monkeypatch):
    short, long = tmp_path / "a", tmp_path / ("b" * 70)
    assert len(str(long)) - len(str(short)) == 69                               # the two dirs do differ in length
    got = [handoff_plan(Site(d, monkeypatch), monkeypatch) for d in (short, long)]
    assert got[0] == got[1]
    assert "<HOME>/api-main" in json.dumps(got[0]) and str(short) not in json.dumps(got[0])   # a path is there, as a marker


# --- compact.tick -----------------------------------------------------------------------------------------------------

def run(cfg, at):
    return compact.tick(cfg, now=at, attached=lambda s: False, input_idle=lambda: None, send=True)


def prompt_calls(env):
    return [[c["session"], c["args"]] for c in env.fake.calls() if c["args"][:2] == ["agent", "prompt"]]


def mask_ids(value):
    """The random id of a request in `state.json` (`"id": "23ad1b"`) is `<ID>`; the log and the prompts hold it as `id=...`,
    which `normalise` already masks."""
    if isinstance(value, dict):
        return {k: "<ID>" if k == "id" and isinstance(v, str) and re.fullmatch(r"[0-9a-f]{6}", v) else mask_ids(v)
                for k, v in value.items()}
    return [mask_ids(v) for v in value] if isinstance(value, list) else value


def walk(env, home, steps):
    """`steps`: [(at, what to do before the tick)]; the rows of every tick, then the log, the state and the prompts."""
    cfg = steps["cfg"]
    rows = []
    for at, before in steps["ticks"]:
        if before:
            before()
        rows.append(normalise(run(cfg, at), home))
    return {"rows": rows, "log": normalise(env.log(), home), "state": mask_ids(normalise(json.loads((compact.root() / "state.json").read_text()), home)),
            "prompts": normalise(prompt_calls(env), home)}


def scenario_soft(env, home):
    cfg = env.config()
    env.agent()
    return {"cfg": cfg, "ticks": [(T0, None), (T0 + 61, None), (T0 + 120, None)]}


def scenario_hard(env, home):
    cfg = env.config()
    env.agent(status="working", ctx=700_000)

    def answered():
        env.ready(T0 + 40)
        env.agent(ctx=700_000, updated=T0 + 40)
    return {"cfg": cfg, "ticks": [(T0, None), (T0 + 30, None), (T0 + 45, answered), (T0 + 56, None)]}


def scenario_cooldown(env, home):
    cfg = env.config(cooldown_minutes=5)
    env.agent(ctx=600_000, warm=False)

    def compacted():
        env.boundary(T0 + 100, pre=600_000, post=320_000)       # the base is above the soft threshold

    def small():
        env.agent(ctx=330_000, updated=T0 + 130)

    def grown():
        env.agent(ctx=400_000, updated=T0 + 1100)
    return {"cfg": cfg, "ticks": [(T0, None), (T0 + 61, None), (T0 + 120, compacted), (T0 + 200, small), (T0 + 1000, None),
                                  (T0 + 1200, grown)]}


def scenario_ready(env, home):
    cfg = env.config()
    env.agent()
    ident = {}

    def answered():
        env.write_default_state(T0 + 70)
        ident["id"] = env.ready(T0 + 75, "clear")

    def new_conversation():
        env.agent(sid="sid-2", ctx=40_000, updated=T0 + 85)

    def resumed():
        env.say(T0 + 95, f"RESUMED id={ident['id']} state={env.default_state()}", sid="sid-2")
        env.agent(sid="sid-2", ctx=42_000, updated=T0 + 96)
    return {"cfg": cfg, "ticks": [(T0, None), (T0 + 61, None), (T0 + 80, answered), (T0 + 90, new_conversation),
                                  (T0 + 100, resumed)]}


def scenario_verified(env, home):
    cfg = env.config()
    env.agent(ctx=600_000, warm=False)
    return {"cfg": cfg, "ticks": [(T0, None), (T0 + 61, None), (T0 + 90, None),
                                  (T0 + 120, lambda: env.boundary(T0 + 100, pre=600_000))]}


COMPACT_SCENARIOS = {"soft": scenario_soft, "hard": scenario_hard, "cooldown": scenario_cooldown, "ready": scenario_ready,
                     "verified": scenario_verified}


LOGGED = {"soft": ["prepare"], "hard": ["prepare", "compact"], "cooldown": ["compact", "verified", "continue", "prepare"],
          "ready": ["prepare", "clear", "resume", "cleared"], "verified": ["compact", "verified"]}


@pytest.mark.parametrize("name", list(COMPACT_SCENARIOS))
def test_compact_tick_rows_of_a_claude_agent_are_what_0_65_0_gave(env, home, utc, name):
    got = walk(env, home, COMPACT_SCENARIOS[name](env, home))
    same(f"compact:{name}", got)
    assert [e["action"] for e in got["log"]] == LOGGED[name]                                     # the scenario did what its name says
    assert len(got["rows"]) >= 3 and all(r[0]["agent"] == "reviewer" for r in got["rows"])    # the walk saw the Claude agent each time
    if name != "verified":
        assert got["prompts"]                                                                  # positive control: it did type into the pane


def test_a_codex_agent_is_not_walked_in_0_65_0(env, home):
    cfg = env.config()
    env.agent(status="idle", ctx=350_000)
    state = env.fake.state()
    state["sessions"]["s1"]["agents"].append({"name": "sandbox", "agent": "codex", "pane_id": "w1:p2", "workspace_id": "w1",
                                              "agent_status": "idle", "state_change_seq": 1, "focused": False,
                                              "agent_session": {"value": "sid-codex"}})
    env.fake.set(state)
    rows = [run(cfg, T0), run(cfg, T0 + 61)]
    same("compact:codex-not-walked", {"rows": normalise(rows, home), "prompts": normalise(prompt_calls(env), home)})
    assert [r["agent"] for tick in rows for r in tick] == ["reviewer", "reviewer"]             # only the Claude agent has a row
    assert {c[1][2] for c in prompt_calls(env)} == {"reviewer"}                                # positive control: reviewer was asked
    assert all(c[1][2] != "sandbox" for c in prompt_calls(env))                                # nothing reached the Codex pane


# --- restart ----------------------------------------------------------------------------------------------------------

def restart_world(site, monkeypatch):
    """`hk restart release-bot` on a stub of Herdr: the transcript answers READY and RESUMED at once."""
    cfg = load(site, top='[defaults]\nmodel = "opus"')
    cdir = site.home / ".claude-work"
    (cdir / "projects" / "-p").mkdir(parents=True, exist_ok=True)
    state = site.home / "state.md"
    state.write_text("# state\n## Background tasks\n- none\n")
    night = datetime(2026, 10, 10, 3, 30).timestamp()
    row = {"session": "s1", "agent": "release-bot", "pane": "w1:p1", "sid": "sid1", "cdir": str(cdir), "status": "idle",
           "age_days": 8.0, "stale": []}
    clock, calls, logged, said = [night], [], [], {}
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    for k in ("READY_MINUTES", "RESUMED_MINUTES"):
        monkeypatch.setattr(restart, k, 0)
    monkeypatch.setattr(restart, "build", lambda: "herdr-kit TEST")
    monkeypatch.setattr(activate, "rows", lambda cfg_, now=None, only=None: [row])
    monkeypatch.setattr(restart, "refusals", lambda *a, **k: [])
    phase = {"exited": False, "started": False}

    def processes(sname, pane):
        if phase["started"]:
            return [{"argv": ["claude", "-n", "Release-Bot", "--model", "opus", "--resume", "sid1"], "argv0": "claude", "cwd": "/p"}]
        if phase["exited"]:
            return [{"name": "zsh", "cwd": "/p"}]
        return [{"argv": ["claude", "-n", "Release-Bot", "--resume", "sid1"], "argv0": "claude", "cwd": "/p"}]
    monkeypatch.setattr(restart, "processes", processes)
    monkeypatch.setattr(compact, "log", logged.append)
    monkeypatch.setattr(compact, "alarm", lambda s, text: logged.append({"action": "ALARM", "reason": text}))

    def call(sname, *args, **kw):
        if args[:2] == ("agent", "read") and "ansi" in args:
            return ""           # herdr.prompt looks at the input box first (tests/test_inputbox.py); not 0.65.0's call
        calls.append([sname, list(args)])
        if args[:2] == ("agent", "prompt"):
            if m := re.search(r"id=([0-9a-f]{6})", args[3]):
                said["id"] = m.group(1)
            if args[3] == "/exit":
                phase["exited"] = True
        if args[:2] == ("pane", "get"):
            return {"result": {"pane": {"pane_id": args[2], "terminal_id": "term_1"}}}
        if args[:2] == ("agent", "start"):
            phase["started"] = True
        return ""
    monkeypatch.setattr(herdr, "call", call)
    monkeypatch.setattr(restart, "answer", lambda cdir_, sid, rx, since: rx.search(
        ("READY-FOR-RESTART id={id} state={state}" if sid else "RESUMED id={id} state=x").format(id=said.get("id"), state=state)))
    return cfg, calls, logged


def test_restart_of_a_claude_agent_is_what_0_65_0_gave(site, monkeypatch, capsys, utc):
    got = {}
    for key, dry in (("dry-run", True), ("run", False)):
        cfg, calls, logged = restart_world(site, monkeypatch)
        ok = restart.restart(cfg, "release-bot", dry_run=dry)
        got[key] = site.n({"ok": ok, "out": capsys.readouterr().out, "calls": calls,
                           "log": [[e["action"], e.get("kind"), e["reason"]] for e in logged]})
    same("restart:claude", got)
    assert got["dry-run"]["ok"] is True and got["dry-run"]["calls"] == []                       # a dry run calls nothing
    assert [c[1][:2] for c in got["run"]["calls"] if c[1][:2] != ["pane", "get"]][:3] == [["agent", "prompt"], ["agent", "prompt"], ["agent", "start"]]


# --- handoff.plan with a Codex agent ---------------------------------------------------------------------------------

def test_handoff_plan_with_a_codex_agent_is_what_0_65_0_gave(site, monkeypatch):
    got = {"both": handoff_plan(site, monkeypatch), "claude-only": handoff_plan(site, monkeypatch, agents=["reviewer"])}
    same("handoff:plan", got)
    both = got["both"]
    assert [m["agent"] for m in both["move"]] == ["reviewer"] and both["refusals"] == [] and both["refused"] == {}   # no refusal
    assert [r["agent"] for r in both["left"]] == ["sandbox"] and set(both["pinned"]) == {"sandbox"}               # the Codex agent is pinned
    assert got["claude-only"]["move"] == both["move"]                                                             # positive control: asked by name, still moves


# --- switch.decide, switch.describe -----------------------------------------------------------------------------------

SESSIONS = [("s1", "claude_work"), ("s2", "claude_spare")]


def snap(pct, age=60, resets_in=3 * 86400):
    return {"at": NOW - age, "seven_day_pct": pct, "seven_day_resets_at": str(NOW + resets_in)}


def decision(snaps, running, state=None, **conf):
    d = switch.decide({**config.SWITCH_DEFAULTS, "enabled": True, **conf}, SESSIONS, snaps, running, state or {}, NOW,
                      handoff_running=False)
    return {"decision": d, "text": switch.describe(d, NOW)}


def test_switch_decision_is_what_0_65_0_gave(utc):
    got = {"limit": decision({"claude_work": snap(99), "claude_spare": snap(40)}, {"s1": True}),
           "quiet": decision({"claude_work": snap(50), "claude_spare": snap(40)}, {"s1": True}),
           "occupied": decision({"claude_work": snap(99), "claude_spare": snap(40)}, {"s1": True, "s2": True}),
           "no-figure": decision({"claude_work": snap(99), "claude_spare": None}, {"s1": True})}
    same("switch:decide", got)
    assert got["limit"]["decision"]["target"] == "s2" and got["limit"]["decision"]["trigger"]["session"] == "s1"
    assert got["quiet"]["decision"]["trigger"] is None and got["quiet"]["decision"]["target"] is None                # positive controls
    assert got["occupied"]["decision"]["target"] is None


# --- the catalog and the [compact] section ------------------------------------------------------------------------------

CATALOG_TABLES = ("compact", "restart", "handoff", "crons")


def catalog_of(lang):
    return {k: v for k, v in i18n.catalog(lang).items() if k.split(".")[0] in CATALOG_TABLES}


@pytest.mark.parametrize("lang", ["en", "pl"])
def test_catalog_texts_of_0_65_0(lang):
    actual = catalog_of(lang)
    kept(f"catalog:{lang}", actual)
    assert {k.split(".")[0] for k in actual} == set(CATALOG_TABLES)                      # every table is there
    assert i18n.message("compact.prepare", lang) == actual["compact.prepare"]


def test_the_compact_section_of_0_65_0_loads_the_same(site):
    cfg = load(site, top='[compact]\nenabled = true\nsoft_threshold = 300000\n'
                         '[[compact.rule]]\nagents = ["reviewer"]\nsoft_threshold = 200000\nallow_clear = false\n')
    kept("compact:section", site.n(cfg.compact))              # 0.66.0 adds the key `providers` (default claude): additive
    assert cfg.compact["enabled"] is True and cfg.compact["rules"][0]["agents"] == ["reviewer"]
    assert cfg.compact["soft_threshold"] == 300000 and cfg.compact["rules"][0]["allow_clear"] is False
