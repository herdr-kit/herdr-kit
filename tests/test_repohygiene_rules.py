# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The repo-hygiene rules: pure functions over the facts of one repository."""
import pytest

from herdr_kit import config, repohygiene as rh

NOW = 1_800_000_000.0
H = 3600.0
CFG = config.repo_hygiene_defaults()


def pr(number, age_h=1.0, *, title="work", author="alice", bot=False, draft=False, head=None, red_h=None, unverified=False):
    return rh.Pr(number=number, title=title, author=author, is_bot=bot, created_at=NOW - age_h * H, is_draft=draft,
                 head=head or f"branch-{number}", red_since=None if red_h is None else NOW - red_h * H,
                 red_unverified=unverified)


def repo(open_prs=(), closed=(), branches=(), delete_on_merge=True):
    return rh.Repo(full="acme/widgets", default_branch="main", delete_on_merge=delete_on_merge,
                   open_prs=list(open_prs), closed=list(closed), branches=list(branches))


def kinds(items):
    return sorted(i.kind for i in items)


def test_stale_pr_threshold():
    assert rh.evaluate(repo([pr(1, 47 + 59 / 60)]), NOW, CFG) == []
    (item,) = rh.evaluate(repo([pr(1, 48 + 1 / 60)]), NOW, CFG)
    assert item.kind == "stale-pr" and item.repo == "acme/widgets" and "#1" in item.text and item.age_h > 48


def test_a_stale_draft_is_its_own_kind_and_never_a_stale_pr():
    items = rh.evaluate(repo([pr(7, 100, draft=True), pr(8, 100)]), NOW, CFG)
    assert kinds(items) == ["stale-draft", "stale-pr"]
    draft = next(i for i in items if i.kind == "stale-draft")
    assert "#7" in draft.text and "draft" in draft.text and "#8" not in draft.text
    assert "#7" not in next(i for i in items if i.kind == "stale-pr").text


def test_a_young_draft_gives_nothing():
    assert rh.evaluate(repo([pr(7, 10, draft=True)]), NOW, CFG) == []


def test_every_item_ends_with_the_hint_of_its_kind():
    r = repo([pr(1, 100), pr(2, 100, draft=True), pr(3, 1, red_h=30),
              pr(4, 1, title="sync (27de397)", author="bot", bot=True), pr(5, 1, title="sync (268a6a1)", author="bot", bot=True)],
             closed=[rh.Closed("gone", NOW - 30 * H)], branches=[rh.Branch("gone", False, NOW)], delete_on_merge=False)
    items = rh.evaluate(r, NOW, CFG)
    assert set(kinds(items)) == {"stale-pr", "stale-draft", "red-check", "bot-duplicates", "dead-branch", "no-delete-on-merge"}
    assert set(rh.HINTS) == set(kinds(items))
    for i in items:
        assert i.text.endswith(rh.HINTS[i.kind]), i.kind


def test_bot_duplicates_name_both_numbers():
    items = rh.evaluate(repo([pr(11, 1, title="chore(ci): sync workflows (27de397)", author="sync-bot", bot=True),
                              pr(12, 1, title="chore(ci): sync workflows (268a6a1)", author="sync-bot", bot=True)]),
                        NOW, CFG)
    (item,) = items
    assert item.kind == "bot-duplicates" and "#11" in item.text and "#12" in item.text


def test_one_bot_pr_is_not_a_duplicate():
    assert rh.evaluate(repo([pr(11, 1, title="sync (27de397)", author="sync-bot", bot=True)]), NOW, CFG) == []


def test_two_bots_with_the_same_prefix_are_counted_per_author():
    prs = [pr(11, 1, title="sync (27de397)", author="bot-a", bot=True), pr(12, 1, title="sync (268a6a1)", author="bot-b", bot=True)]
    assert rh.evaluate(repo(prs), NOW, CFG) == []


def test_two_human_prs_with_the_same_prefix_are_not_duplicates():
    prs = [pr(11, 1, title="sync (27de397)"), pr(12, 1, title="sync (268a6a1)")]
    assert rh.evaluate(repo(prs), NOW, CFG) == []


def test_bot_duplicates_threshold_is_configurable():
    prs = [pr(n, 1, title=f"sync ({n}0de397)", author="b", bot=True) for n in (1, 2)]
    assert rh.evaluate(repo(prs), NOW, {**CFG, "bot_duplicates": 3}) == []


def test_red_check_threshold():
    assert rh.evaluate(repo([pr(1, 1, red_h=23)]), NOW, CFG) == []
    (item,) = rh.evaluate(repo([pr(1, 1, red_h=25)]), NOW, CFG)
    assert item.kind == "red-check" and "#1" in item.text and "required unknown" not in item.text
    assert item.age_h == pytest.approx(25)


def test_red_check_without_required_information_says_so():
    (item,) = rh.evaluate(repo([pr(1, 1, red_h=25, unverified=True)]), NOW, CFG)
    assert "(required unknown)" in item.text


def test_dead_branch_is_reported_24_hours_after_the_pr_closed():
    br = [rh.Branch("old", False, NOW - 40 * H)]
    assert rh.evaluate(repo(closed=[rh.Closed("old", NOW - 23 * H)], branches=br), NOW, CFG) == []
    (item,) = rh.evaluate(repo(closed=[rh.Closed("old", NOW - 25 * H)], branches=br), NOW, CFG)
    assert item.kind == "dead-branch" and "old" in item.text


def test_dead_branch_never_the_default_a_protected_one_or_one_with_an_open_pr():
    closed = [rh.Closed(n, NOW - 30 * H) for n in ("main", "rel", "live")]
    branches = [rh.Branch("main", False, NOW), rh.Branch("rel", True, NOW), rh.Branch("live", False, NOW)]
    assert rh.evaluate(repo([pr(1, 1, head="live")], closed, branches), NOW, CFG) == []


def test_dead_branch_needs_the_branch_to_exist():
    assert rh.evaluate(repo(closed=[rh.Closed("deleted", NOW - 30 * H)]), NOW, CFG) == []


def test_no_delete_on_merge():
    assert rh.evaluate(repo(delete_on_merge=True), NOW, CFG) == []
    (item,) = rh.evaluate(repo(delete_on_merge=False), NOW, CFG)
    assert item.kind == "no-delete-on-merge"
    assert item.text.endswith("it is the owner's own setting, so no one needs to be asked first.")


def test_items_name_numbers_sorted():
    items = rh.evaluate(repo([pr(30, 100), pr(4, 100)]), NOW, CFG)
    assert items[0].text.index("#4") < items[0].text.index("#30")


def test_the_age_of_an_item_is_the_oldest_in_the_line():
    (item,) = rh.evaluate(repo([pr(1, 60), pr(2, 100)]), NOW, CFG)
    assert item.age_h == pytest.approx(100)


@pytest.mark.parametrize("title, want", [
    ("chore(ci): sync .github workflows (27de397)", "chore(ci): sync .github workflows"),
    ("Release acme_widgets 0.5.0", "release acme_widgets"),
    ("Bump lib to v1.2.3-rc1 (#12)", "bump lib to (#12)"),
    ("Fix   THE   thing", "fix the thing"),
    ("sync () abc", "sync abc"),
])
def test_title_prefix(title, want):
    assert rh.title_prefix(title) == want


def test_orphan_branches():
    r = repo([pr(1, 1, head="has-pr")],
             closed=[rh.Closed("had-pr", NOW - 90 * 24 * H)],
             branches=[rh.Branch("old", False, NOW - 31 * 24 * H), rh.Branch("recent", False, NOW - 29 * 24 * H),
                       rh.Branch("main", False, NOW - 99 * 24 * H), rh.Branch("rel", True, NOW - 99 * 24 * H),
                       rh.Branch("has-pr", False, NOW - 99 * 24 * H), rh.Branch("had-pr", False, NOW - 99 * 24 * H)])
    assert rh.orphan_branches(r, NOW) == ["old"]
    assert rh.orphan_branches(r, NOW, days=20) == ["old", "recent"]
