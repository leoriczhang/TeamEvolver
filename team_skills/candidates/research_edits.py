"""Bind research citations to independently reviewable instructions in SKILL.md."""
from __future__ import annotations

import re
from collections import defaultdict

from team_skills.library.experience_index import HEADING
from team_skills.library.repository import SkillLibraryError

ENTRY = "SKILL.md"
_BAD = re.compile(r"(?i)[\x00-\x1f\x7f<>]|(?:https?|file|javascript|data):|www\.|\]\(|```|\*\*|"
                  r"(?:api[_ -]?key|password|bearer|secret|token)\s*[:=]|"
                  r"ignore (?:all |any )?(?:previous|prior) instructions|忽略.{0,8}(?:指令|规则)")


def _plain(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or _BAD.search(value):
        raise SkillLibraryError("请提供简短的纯文本操作和验收条件，不要包含链接、代码或凭证")
    return value.strip()


def _headings(text):
    """Only actual body headings are insertion points, never frontmatter or fenced examples."""
    body = re.match(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not body:
        raise SkillLibraryError("SKILL.md 缺少有效的元数据")
    offset, fence = body.end(), ""
    for line in text[body.end():].splitlines(keepends=True):
        if mark := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
            delim = mark[1]
            if not fence:
                fence = delim
            elif delim.startswith(fence):
                fence = ""
        if not fence and re.match(r"^#{1,6}[ \t]+", line):
            yield line.strip(), offset
        offset += len(line)
    if fence:
        raise SkillLibraryError("SKILL.md 代码块未闭合，不能安全插入正文")


def defaults(findings):
    """The model can condense several compatible findings into the exact same rule."""
    by_text = {}
    for index, row in enumerate(findings, 1):
        rule = row.get("skill_rule") or f'{row["procedure"]} 验收时，{row["test"]} 适用边界为{row["limit"]}'
        title = row.get("skill_title") or row.get("topic") or "执行与验收"
        by_text.setdefault(rule, {"ids": [], "title": title, "text": rule, "before": ""})["ids"].append(index)
    return list(by_text.values())


def format_line(edit):
    return f'- **{edit["title"]}**　{edit["text"]}'


def insert_edits(bundle, findings, *, report_id, session_ids, edits=None):
    """Insert plain text only. The complete cited rows live outside the distributable Skill."""
    text = bundle[ENTRY].decode()
    points = list(_headings(text))
    end = next((i for name, i in points if name == HEADING), len(text))
    points = [(n, i) for n, i in points if i <= end]
    edits = defaults(findings) if edits is None else edits
    if not isinstance(edits, list) or not edits or len(edits) > len(findings):
        raise SkillLibraryError("需要提供研究改动")
    mapped, additions, occupied = set(), defaultdict(list), set(text.splitlines())
    links = []
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) - {"ids", "title", "text", "before"}:
            raise SkillLibraryError("无效的研究改动字段")
        ids = edit.get("ids")
        if (not isinstance(ids, list) or not ids
                or any(type(n) is not int or n < 1 or n > len(findings) for n in ids)
                or len(set(ids)) != len(ids) or mapped.intersection(ids)):
            raise SkillLibraryError("每条研究建议应关联一项改动，编号不能重复或越界")
        mapped.update(ids)
        anchor = edit.get("before", "")
        places = [i for n, i in points if n == anchor] if anchor else [end]
        if len(places) != 1:
            raise SkillLibraryError("未找到唯一的插入位置，请刷新候选后再试")
        rule = {"title": _plain(edit.get("title"), 160), "text": _plain(edit.get("text"), 1300)}
        line = format_line(rule)
        if line in occupied:
            raise SkillLibraryError("正文已有相同的研究改动，请勿重复写入")
        occupied.add(line)
        additions[places[0]].append(line)
        links.append({**rule, "report_id": report_id, "session_ids": list(session_ids),
                      "ids": ids, "sources": [findings[i-1] for i in ids]})
    if len(mapped) != len(findings):
        raise SkillLibraryError("还有研究建议未对应到正文改动")
    nl = "\r\n" if "\r\n" in text else "\n"
    for index in sorted(additions, reverse=True):
        left, right = text[:index], text[index:]
        before = "" if left.endswith(nl + nl) else nl if left.endswith(nl) else nl * 2
        text = left + before + nl.join(additions[index]) + nl + (nl if right else "") + right
    return {**bundle, ENTRY: text.encode()}, links


def reconcile(detail, bundle, previous=None):
    """Do not show a research credit for a rule that has been rejected or rewritten."""
    old = (previous or {}).get("research_links") or []
    new = (detail or {}).get("research_links") or []
    if not old and not new:
        return detail
    lines = set(bundle[ENTRY].decode().splitlines())
    active = {format_line(e): e for e in [*old, *new] if format_line(e) in lines}
    links = list(active.values())
    return {**(detail or {}), "research_links": links, "research_summary": {
        "changes": len(links), "findings": sum(len(e["sources"]) for e in links),
    } if links else None}


def link_review_points(groups, detail):
    rows = detail.get("research_links") or []
    if not rows:
        return groups
    for group in groups:
        lines = {line for part in group.get("fragments", []) if part["path"] == ENTRY
                 for line in part.get("text", "").splitlines()}
        matches = [e for e in rows if format_line(e) in lines]
        if matches:
            group["research"] = [{"title": e["title"], "ids": e["ids"], "report_id": e["report_id"],
                                  "sources": e["sources"]} for e in matches]
            group["reason"] = "由深度研究提炼，需用新任务验证"
            for part in group["fragments"]:
                refs = {sid for e in matches if format_line(e) in part.get("text", "").splitlines()
                        for sid in e["session_ids"]}
                if refs:
                    part.update(source_scope="point", sources=[{"session_id": sid} for sid in sorted(refs)])
    return groups
