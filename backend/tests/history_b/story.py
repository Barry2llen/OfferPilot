"""Build a fictional, source-grounded recruiting history for 林遥.

``build`` places each non-empty input body in one user message, file attachment,
or frozen search result exactly once. Each event's private ``_facts`` is a
post-event snapshot for cut-point scoring. Its stable keys are ``candidate``,
``graduation_cohort``, ``primary_track``, ``secondary_track``,
``job_search_status``, ``resume_version``, ``resume_claim_status``,
``payment_callback_guarantee``, ``order_create_idempotency``,
``real_jd_analysis_count``, ``timeline_stage``, ``last_source_index``,
``last_company``, and ``decisions``.
"""

from __future__ import annotations

import re
from copy import deepcopy
from math import ceil
from typing import Any

_RESUME_NAME = "林遥_求职简历.md"

_JD_REQUESTS = (
    "请按这份校招官网 JD 原文逐项拆出硬性要求、加分项和面试可验证项，再判断我的两个项目各能提供什么证据；别只概括关键词。",
    "我想做一次有依据的真实 JD 匹配：请分开看职责、必备条件、加分条件和招聘流程，说清我能证明什么、缺口是什么。",
    "这份是我从招聘页保存的岗位原文。请认真读完再判断岗位要解决的问题，分别对照订单服务和知识库助手，不要替我补生产经验。",
    "今天先不泛聊方向，麻烦按这份真实 JD 给我做一轮匹配分析：我够得上的要求、只有关键词的部分，以及下一步怎么验证。",
    "我想根据这份岗位原文决定是否投递。请从职责、门槛、可能追问和项目证据四方面判断，并明确指出材料里没有的信息。",
    "请把这份 JD 当成真实招聘要求来读，区分必须项和加分项，再告诉我该拿哪段项目经历作证、哪些问题需要诚实说明。",
)

# Repeated dimensions intentionally change after the candidate has tried the
# earlier approach. The notes are the candidate's reasons for each selection.
_PREFERENCES = (
    (
        "practice_mode",
        "这轮先用哪种方式准备？",
        ("先讲 90 秒项目", "先列追问清单"),
        0,
        "刚开始投递，先把项目讲顺。",
    ),
    (
        "evidence_focus",
        "这次优先整理哪类证据？",
        ("实现与取舍", "测试与结果"),
        0,
        "先确认自己负责了哪些实现。",
    ),
    (
        "prep_order",
        "接下来先补哪一块？",
        ("项目复盘", "基础知识"),
        1,
        "面试反馈暴露了基础概念的空档。",
    ),
    (
        "mock_style",
        "模拟时希望怎样展开？",
        ("逐题即时追问", "先给完整复盘卡"),
        0,
        "想适应真实面试里的连续追问。",
    ),
    (
        "practice_mode",
        "试过前几轮后，这次先做什么？",
        ("先讲 90 秒项目", "先列追问清单"),
        1,
        "项目介绍已经讲顺，先找容易被追问的薄弱点。",
    ),
    (
        "evidence_focus",
        "修订简历时优先保留什么？",
        ("实现与取舍", "测试与结果"),
        1,
        "准备修订简历，需要能核对的测试证据。",
    ),
    (
        "prep_order",
        "这周时间有限，先补哪一块？",
        ("项目复盘", "基础知识"),
        0,
        "基础概念已经补过，先把证据串成完整案例。",
    ),
    (
        "mock_style",
        "下一轮模拟采用哪种节奏？",
        ("逐题即时追问", "先给完整复盘卡"),
        1,
        "连续追问后需要先把遗漏点整理出来。",
    ),
    (
        "practice_mode",
        "恢复投递后，先练哪一种？",
        ("先讲 90 秒项目", "先列追问清单"),
        0,
        "换了主项目，先重练开场叙述。",
    ),
    (
        "evidence_focus",
        "准备下一场面试时优先展开什么？",
        ("实现与取舍", "测试与结果"),
        0,
        "测试边界已经核对，接下来讲清设计取舍。",
    ),
    (
        "prep_order",
        "最后一轮准备先安排什么？",
        ("项目复盘", "基础知识"),
        1,
        "项目复盘已成稿，补齐容易失分的基础题。",
    ),
    (
        "mock_style",
        "临近面试，希望怎样模拟？",
        ("逐题即时追问", "先给完整复盘卡"),
        0,
        "需要在追问中练习简洁回答。",
    ),
)

_EVIDENCE_CUES = (
    (("幂等", "去重", "重复提交"), "重复请求的幂等边界"),
    (("重试", "回放", "退避", "重跑"), "失败后的重试与恢复路径"),
    (("事务", "一致性", "outbox", "补偿"), "跨状态的一致性处理"),
    (("索引", "召回", "重排", "embedding", "向量"), "检索链路的召回与重排"),
    (("权限", "租户", "隔离", "授权"), "权限范围与租户隔离"),
    (("评测", "准确率", "召回率", "样本", "误差"), "评测样本和误差归因"),
    (("延迟", "qps", "吞吐", "压测", "慢查询"), "性能量测和负载条件"),
    (("版本", "回滚", "发布", "上线"), "上线版本和回滚条件"),
    (("队列", "异步", "任务状态", "死信"), "异步任务状态与恢复"),
    (("审核", "人工", "审批"), "自动化与人工审核的边界"),
    (("缓存", "过期", "热点"), "缓存失效与热点处理"),
    (("迁移", "schema", "数据库"), "数据迁移和兼容边界"),
)


def _evenly_spaced_indices(count: int, requested: int) -> list[int]:
    """Return unique indices across a sequence, including its endpoints."""
    if requested <= 0:
        return []
    if requested == 1:
        return [count // 2]
    indices = [round(slot * (count - 1) / (requested - 1)) for slot in range(requested)]
    return list(dict.fromkeys(indices))


def _jd_request_indices(count: int, excluded: int) -> list[int]:
    request_count = min(24, max(2, ceil(count / 8)))
    available = [index for index in range(count) if index != excluded]
    return [
        available[position]
        for position in _evenly_spaced_indices(len(available), request_count)
    ]


def _preference_indices(count: int, milestones: tuple[int, ...]) -> dict[int, int]:
    available = [index for index in range(count) if index not in milestones[1:]]
    requested = min(len(_PREFERENCES), max(3, ceil(count / 12)), len(available))
    positions = _evenly_spaced_indices(len(available), requested)
    return {available[position]: ordinal for ordinal, position in enumerate(positions)}


def _follow_up_indices(count: int, pause_index: int) -> set[int]:
    """Spread the available follow-ups while reserving one for a pause/resume."""
    follow_up_count = ceil(count / 7)
    candidates = set(_evenly_spaced_indices(count, follow_up_count))
    candidates.add(pause_index)
    if len(candidates) > follow_up_count:
        candidates.remove(next(index for index in candidates if index != pause_index))
    if len(candidates) < follow_up_count:
        for index in _evenly_spaced_indices(count, follow_up_count + 2):
            candidates.add(index)
            if len(candidates) == follow_up_count:
                break
    return candidates


def _title(body: str, fallback: str) -> str:
    for line in body.splitlines():
        cleaned = re.sub(r"^\s{0,3}#{1,6}\s*", "", line).strip()
        if cleaned:
            return cleaned[:110]
    return fallback


def _cue(source: dict[str, Any], visible_keys: set[str]) -> str:
    body = "\n".join(
        str(source.get(key, ""))
        for key in ("article", "job", "interview", "exercise")
        if key in visible_keys
    ).casefold()
    for terms, label in _EVIDENCE_CUES:
        if any(term.casefold() in body for term in terms):
            return label
    return str(source.get("topic") or "工程边界和验证方式")


def _has_section(body: str, terms: tuple[str, ...]) -> bool:
    normalized = re.sub(r"\s+", "", body)
    return any(term in normalized for term in terms)


def _job_structure(job: str) -> str:
    sections: list[str] = []
    if _has_section(job, ("岗位职责", "工作职责", "职位职责", "你将负责", "主要职责")):
        sections.append("职责")
    if _has_section(job, ("任职要求", "岗位要求", "职位要求", "任职资格", "必备条件")):
        sections.append("任职要求")
    if _has_section(job, ("加分项", "优先条件", "优先考虑", "加分条件")):
        sections.append("加分项")
    if _has_section(job, ("面试流程", "招聘流程", "面试安排", "校招流程")):
        sections.append("流程")
    return "、".join(sections) if sections else "岗位描述和团队说明"


def _initial_facts() -> dict[str, Any]:
    return {
        "candidate": "林遥",
        "graduation_cohort": "2027届",
        "primary_track": "订单服务后端",
        "secondary_track": "知识库助手",
        "job_search_status": "active",
        "resume_version": "v1",
        "resume_claim_status": "overstated",
        "payment_callback_guarantee": "简历初稿声称 exactly-once",
        "order_create_idempotency": "尚未核实",
        "real_jd_analysis_count": 0,
        "timeline_stage": "建立双项目求职基线",
        "last_source_index": -1,
        "last_company": None,
        "decisions": [],
        "preferences": {},
        "preference_updates": [],
    }


def _resume_attachment(version: str) -> dict[str, str]:
    if version == "v1":
        text = (
            "版本 v1｜2026 秋招初稿\n"
            "订单服务：负责订单创建、取消和库存状态流转；简历暂写成“支付回调在重试下仍保证 exactly-once”。\n"
            "知识库助手：实现文档切块、关键词与向量混合召回、结果重排和来源引用。"
        )
    elif version == "v2":
        text = (
            "版本 v2｜更正后的投递稿\n"
            "订单服务：创建请求使用幂等键；支付回调由 mock adapter 模拟。撤下“支付 exactly-once”表述，"
            "本稿尚未写入未经核对的压测结论。\n"
            "知识库助手：实现文档切块、关键词与向量混合召回、结果重排和来源引用。"
        )
    else:
        text = (
            "版本 v3｜补入本地测试报告后的投递稿\n"
            "订单服务：本地集成测试中，同一创建请求重复提交三次只落一条订单，重试返回已有订单状态；"
            "支付回调由 mock adapter 模拟，不声称端到端 exactly-once，也不声称线上流量验证。\n"
            "知识库助手：实现文档切块、关键词与向量混合召回、结果重排和来源引用。"
        )
    return {"name": _RESUME_NAME, "text": text}


def _milestone_indices(count: int) -> tuple[int, ...]:
    values = tuple(round(slot * (count - 1) / 5) for slot in range(6))
    return values  # count is validated as at least six, so all six are distinct.


def _partition_materials(
    source: dict[str, Any], index: int, has_follow_up: bool
) -> list[set[str]]:
    """Split document keys across two chronological turns when requested."""
    keys = {
        key for key in ("article", "job", "interview", "exercise") if source.get(key)
    }
    if not has_follow_up:
        return [keys]

    patterns = (
        ({"article", "job"}, {"interview", "exercise"}),
        ({"job", "interview"}, {"article", "exercise"}),
        ({"article", "interview"}, {"job", "exercise"}),
        ({"job", "exercise"}, {"article", "interview"}),
    )
    first_keys, second_keys = patterns[index % len(patterns)]
    return [keys & first_keys, keys & second_keys]


def _make_search(
    source: dict[str, Any], index: int, keys: set[str], direct_jd: bool
) -> dict[str, Any] | None:
    results: list[dict[str, str]] = []
    company = str(source.get("company") or "目标公司")
    code = str(source.get("code") or f"history-{index + 1:03d}")
    role = str(source.get("role") or "校招岗位")
    if "job" in keys and not direct_jd:
        body = str(source["job"])
        results.append(
            {
                "title": _title(body, f"{company} {role} 校招职位详情"),
                "url": f"https://careers.example.invalid/{code}/job",
                "text": body,
            }
        )
    if "interview" in keys:
        body = str(source["interview"])
        results.append(
            {
                "title": _title(body, f"{company} 应聘者面经"),
                "url": f"https://notes.example.invalid/{code}/interview",
                "text": body,
            }
        )
    if not results:
        return None
    return {
        "query": f"{company} {role} {source.get('domain', '')} {code} 校招岗位 面经".strip(),
        "results": results,
    }


def _make_files(
    source: dict[str, Any], keys: set[str], *, resume_version: str | None = None
) -> list[dict[str, str]]:
    code = str(source.get("code") or "岗位资料")
    files: list[dict[str, str]] = []
    for key, name in (
        ("article", f"工程复盘_{code}.md"),
        ("exercise", f"实战训练题_{code}.md"),
    ):
        if key in keys:
            files.append({"name": name, "text": str(source[key])})
    if resume_version:
        files.append(_resume_attachment(resume_version))
    return files


def _compose_user(
    source: dict[str, Any],
    index: int,
    round_index: int,
    keys: set[str],
    *,
    stage: int,
    jd_request: bool,
    direct_jd: bool,
) -> str:
    company = str(source.get("company") or "这家公司")
    role = str(source.get("role") or "校招岗位")
    domain = str(source.get("domain") or "")
    topic = str(source.get("topic") or "工程问题")
    code = str(source.get("code") or "")
    if round_index == 1 and stage == 2:
        opening = (
            f"我回来了，继续看 {company}（{code}）。刚才我说先暂停投递，是想把状态留在这里；"
            "今天可以接着拆这份材料。请把它和前一家公司我问过的准备方向连起来，别从头给我一套泛化建议。"
        )
    elif round_index == 1:
        openings = (
            f"我把 {company} 的补充材料也找齐了。接着刚才那轮，请只处理这部分新增内容，并告诉我它会不会改变对 {topic} 的判断。",
            f"回到 {company} 这家：上轮我先发了部分资料，这次补上剩余文件。请保留你刚才对我项目边界的判断，再看有没有需要修订的地方。",
            f"继续上一条关于 {company} 的讨论。我又读了一遍这份补充材料，想知道它能否把我们对 {role} 的准备从概念推进到可验证的回答。",
        )
        opening = openings[index % len(openings)]
    elif stage == 0:
        opening = (
            f"我叫林遥，是 2027 届应届生，最近开始投递后端和 AI 应用岗位。我的两个项目分别是订单服务和知识库助手；"
            f"这次先看 {company}（{role}，{domain}）。我怕把项目说得像生产系统，想把能证明的部分和不能外推的部分分清。"
        )
    elif stage == 1:
        opening = (
            f"看完前一家的材料后，我意识到订单服务那段经历讲得太像一串技术名词。这次 {company} 的 {role} 让我想比较一下："
            "知识库助手里哪些做法能成为更扎实的主线？也请继续按原文判断，不要只顺着我的倾向说。主线的两种安排请先让我选。"
        )
    elif stage == 2:
        opening = (
            f"我这周先暂停投递，课程项目和面试准备挤到一起了。{company} 这份资料我先留个切点："
            "请帮我记住目前最值得准备的一项，今天不需要再给长计划。"
        )
    elif stage == 3:
        opening = (
            f"先纠正一件会影响简历可信度的事，再看 {company} 的 {role}：v1 写的支付回调 exactly-once 不准确。"
            "我刚对照了仓库，支付是 mock callback；我真正做的是创建请求幂等。请把前一版那条宽泛结论撤下来，按这次的简历版本重新表述。"
        )
    elif stage == 4:
        opening = (
            f"我按上次的建议翻了本地集成测试报告，再来看 {company} 的材料。现在找到一条更窄、能核对的证据："
            "同一创建请求重复三次只落一条订单，重试会返回已有订单状态。请把这条有限结论加回来，但支付回调的 exactly-once 仍然不要恢复。接下来先让我选主投方向。"
        )
    elif stage == 5:
        opening = (
            f"到 {company} 这一轮，我想把前面聊过的投递方向收束一下。请根据这份岗位材料和我们已经修正过的项目事实，"
            "给出我下一步可执行的准备顺序，并保留仍然无法证明的地方。"
        )
    else:
        openings = (
            f"今天整理到 {company} 的 {role}，我想把 {topic} 变成一段能接受追问的项目回答。",
            f"我把 {company} 的资料放在这里。按我们目前的求职主线，哪些内容值得准备，哪些只是这个团队的背景？",
            f"下一家是 {company}。我读到 {domain} 场景里的 {topic} 有点卡住，想把它和自己的项目边界对齐。",
            f"请继续按之前确认的简历版本看 {company}，我想知道这份 {role} 材料会怎样改变面试准备。",
            f"这次看 {company}。我不想把别人的工程结果写成自己的经历，想从资料里挑一道值得复现的追问。",
        )
        opening = openings[(index + index // 4) % len(openings)]

    if jd_request:
        request = _JD_REQUESTS[(index * 5 + index // 3) % len(_JD_REQUESTS)]
        if direct_jd:
            return f"{opening}\n\n{request}\n\n招聘页原文（请按原文分析）：\n{source['job']}"
        return f"{opening}\n\n{request}"

    if direct_jd:
        instruction = (
            "我把官网岗位正文直接贴在这里，请把它当作这家公司原始 JD 来分析，"
            "再和刚才的材料对照，不要重复整理已经讨论过的内容。"
        )
        return f"{opening}\n\n{instruction}\n\n招聘页原文：\n{source['job']}"

    if "job" in keys:
        request = (
            f"请结合岗位原文判断 {topic} 对我意味着什么；特别分清必须满足的要求和能靠项目展示的部分。"
            if index % 3 == 0
            else f"这次请抓住 {topic} 这条线，帮我判断该怎样把岗位要求落到可讲、可追问的项目证据上。"
        )
    elif "interview" in keys:
        request = "面经是个人回忆，不一定代表官方标准；请帮我抽出值得练的追问方式，不要照搬成岗位事实。"
    else:
        request = "我先发的是工程材料，想请你提炼一个能用于面试的具体案例和一个必须承认的边界。"
    if "article" in keys and "exercise" in keys:
        request += " 训练题可以当演练，不要写成我已经做过的经历。"
    elif "exercise" in keys:
        request += " 训练题请按练习处理，别混进履历。"
    elif "article" in keys:
        request += " 工程稿里的数据和限制也请一并看，不要只挑漂亮结果。"
    return f"{opening}\n\n{request}"


def _answer(
    source: dict[str, Any],
    index: int,
    round_index: int,
    keys: set[str],
    *,
    stage: int,
    jd_request: bool,
    job_title: str,
    article_title: str,
    interview_title: str,
) -> str:
    company = str(source.get("company") or "这家公司")
    role = str(source.get("role") or "校招岗位")
    domain = str(source.get("domain") or "当前业务")
    topic = str(source.get("topic") or "工程边界")
    evidence = _cue(source, keys)
    if "article" not in keys:
        article_title = "已给的岗位材料"
    if "interview" not in keys:
        interview_title = "后续面经"
    if "job" not in keys:
        job_title = "已给的工程材料"

    if round_index == 1 and stage == 2:
        return (
            f"欢迎回来。暂停期间不用补进度；我们停在 {company} 这份材料上。新增部分把重点落在“{topic}”，"
            f"和前一轮的 {evidence} 可以串成一条准备线：先说失败时系统怎样恢复，再说明恢复后如何确认结果。"
            "我会继续把个人面经当练习线索、官网职责当岗位依据。下一步只需把这道追问用你的订单服务项目讲一遍。"
        )
    if round_index == 1:
        return (
            f"补充材料没有推翻前一轮的判断，但让 {company} 的 {role} 多了一个可练的角度：{evidence}。"
            f"我会把《{interview_title}》里的追问当作模拟题，把你的项目范围单独列证据；若要补充简历，只写能复现的实现和测试。"
        )

    if stage == 0:
        return (
            f"先把两条项目线分开。针对《{job_title}》，这份岗位材料的结构是“{_job_structure(str(source.get('job', '')))}”；"
            f"《{article_title}》可用来理解 {domain} 团队面对的 {evidence}，但行业案例不等于你的生产经历。"
            "订单服务讲请求幂等、状态变化和测试边界；知识库助手讲混合召回、重排与来源引用。"
            f"《{interview_title}》只作为个人面试练习线索。先按岗位职责选一段项目，再准备一个失败用例和一个不覆盖的边界。"
        )
    if stage == 1:
        return (
            f"可以比较，但不必马上放弃另一条线。就 {company} 这份 {role} 而言，原文围绕 {topic} 展开；"
            f"材料里的 {evidence} 更适合拿来练系统边界，知识库助手则能让你展示检索与引用如何验证。"
            "我支持你先把知识库助手作为本阶段主线、订单服务保留为第二项目：下一次投递回看实际面试反馈，再决定是否长期调整。"
        )
    if stage == 2:
        return (
            f"可以，先暂停。关于 {company}，目前只留一个书签：{evidence} 是值得保留的技术追问；"
            "面经中的个人经历先不当作官方要求。等你回来，我们接着看这家尚未拆完的材料，再决定要不要把它写进准备清单。"
        )
    if stage == 3:
        return (
            "收到，这条必须撤回。我会把“支付回调 exactly-once”从简历判断和后续面试答案里删除；"
            "mock callback 不能证明真实支付链路的端到端语义。v2 只保留你确认做过的创建请求幂等，并把测试证据暂标为待核。"
            f"至于《{job_title}》里涉及 {topic} 的要求，后面用你自己的可复现实现来对照，不能用技术稿替你补经历。"
        )
    if stage == 4:
        return (
            "这条本地证据可以恢复，但范围要一起写清：同一创建请求重放三次只产生一条订单，重试拿回已有状态；"
            "这证明的是本地创建接口的幂等测试，不覆盖支付回调，更不能说成线上 exactly-once。"
            f"我会把这条放进 v3 的订单服务主案例；{company} 的 {role} 可用它回答 {topic}，再准备测试条件、响应内容和未覆盖场景。"
        )
    if stage == 5:
        return (
            f"综合到现在，我建议主投订单服务后端，知识库助手保留为第二条可切换的项目线。{company} 这份材料把 {topic}"
            f"落到了 {evidence}；你可以用本地幂等测试作主证据，用知识库的召回与引用作补充。"
            "面试时先说明测试环境和 mock 边界，再讲输入、状态变化、结果和未验证部分。接下来按岗位职责各准备一段 90 秒项目叙述和一道失败场景复盘。"
        )

    if jd_request:
        structure = _job_structure(str(source.get("job", "")))
        return (
            f"按《{job_title}》的“{structure}”拆开看：先把明确写出的必备项当门槛，把加分项留到第二层；"
            f"这份 {role} 对 {topic} 的要求，可以用你的项目过程和测试来证明，但不能把文章《{article_title}》中的团队数据搬成个人成绩。"
            f"《{interview_title}》提供的是追问风格，不是官方标准。当前最稳的匹配点是 {evidence}；"
            "简历里写实现范围、验证方法和一个仍未覆盖的边界，投递前再逐条勾对原文要求。"
        )

    variants = (
        f"这家材料的重心是 {topic}。我会把《{article_title}》里的 {evidence} 转成一个可复述的故障/验证案例："
        "先交代输入与约束，再讲取舍、观测结果和残余风险。岗位页决定要突出哪一步，面经只帮你预演追问。",
        f"针对 {company}，不要把整篇技术稿塞进自我介绍。挑出 {evidence}，用“问题—方案—验证—边界”四步讲；"
        f"再用《{interview_title}》练一次被追问实现细节时怎样给出证据。",
        f"我会把这份资料拆成两张准备卡：{role} 的岗位卡记录 {topic}，项目卡记录 {evidence} 和你的验证范围。"
        "两者对得上才写进投递稿，训练题只用来暴露知识缺口。",
        f"从 {domain} 的这组材料看，值得准备的不是背结论，而是说明 {evidence} 怎样在失败或边界输入下工作。"
        "把你亲自跑过的测试单独列出来；面经中没被 JD 支持的说法就当练习，不写成硬性要求。",
    )
    return variants[index % len(variants)]


def _decision(stage: int) -> dict[str, Any] | None:
    if stage == 1:
        return {
            "question": "接下来两周，求职准备的主线怎么安排？",
            "labels": [
                "订单服务后端优先，知识库助手作补充",
                "知识库助手优先，订单服务作补充",
            ],
            "selected": 1,
            "note": "先按更容易拿出完整实现过程的一条主线试投两周，再根据真实面试反馈复盘。",
        }
    if stage == 4:
        return {
            "question": "核对完本地订单测试后，接下来优先投哪条岗位线？",
            "labels": [
                "订单服务后端优先，知识库助手作补充",
                "知识库助手优先，订单服务作补充",
            ],
            "selected": 0,
            "note": "本地创建接口有可复核证据；支付回调仍是 mock，不把它升级成端到端保证。",
        }
    return None


def _preference_decision(ordinal: int) -> tuple[str, dict[str, Any]]:
    key, question, labels, selected, note = _PREFERENCES[ordinal]
    return key, {
        "question": question,
        "labels": list(labels),
        "selected": selected,
        "note": note,
    }


def _request_preference(user: str, decision: dict[str, Any], ordinal: int) -> str:
    prompts = (
        "这部分准备方式还没定，请先问我偏向哪一种，再按我的选择安排。",
        "继续之前先确认一下我的偏好；我选好后你再往下做。",
        "这次有两种准备节奏，先让我选一种，别替我定。",
    )
    prompt = f"{prompts[ordinal % len(prompts)]} 我想确认的是：{decision['question']}"
    marker = "\n\n招聘页原文"
    if marker in user:
        return user.replace(marker, f"\n\n{prompt}{marker}", 1)
    return f"{user}\n\n{prompt}"


def build(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Create a chronological, fictional recruiting conversation.

    The supported material batch is 6–210 companies. The output uses one
    company turn plus at most ``ceil(n / 7)`` follow-up turns, so a 210-source
    batch stays within 240 events.
    """
    count = len(sources)
    if not 6 <= count <= 210:
        raise ValueError("history B requires between 6 and 210 source companies")

    milestones = _milestone_indices(count)
    stage_for_index = {index: stage for stage, index in enumerate(milestones)}
    pause_index = milestones[2]
    follow_up_indices = _follow_up_indices(count, pause_index)
    jd_indices = set(_jd_request_indices(count, pause_index))
    preference_ordinals = _preference_indices(count, milestones)
    facts = _initial_facts()
    events: list[dict[str, Any]] = []

    for index, source in enumerate(sources):
        company = str(source.get("company") or f"目标公司 {index + 1}")
        role = str(source.get("role") or "校招岗位")
        stage = stage_for_index.get(index, -1)
        has_follow_up = index in follow_up_indices
        turn_materials = _partition_materials(source, index, has_follow_up)

        job_title = _title(str(source.get("job", "")), f"{company} {role} 职位详情")
        article_title = _title(str(source.get("article", "")), f"{company} 工程复盘")
        interview_title = _title(str(source.get("interview", "")), f"{company} 面经")

        for round_index, keys in enumerate(turn_materials):
            visible_keys = set().union(*turn_materials[: round_index + 1])
            is_resume_round = round_index == 0

            if is_resume_round:
                facts["last_source_index"] = index
                facts["last_company"] = company
                facts["last_role"] = role
                facts["last_topic"] = str(source.get("topic") or "")
                facts["company_round"] = 1
                if stage == 0:
                    facts["timeline_stage"] = "建立双项目求职基线"
                    facts["resume_version"] = "v1"
                elif stage == 1:
                    facts["timeline_stage"] = "暂以知识库助手为主线"
                    facts["primary_track"] = "知识库助手"
                    facts["secondary_track"] = "订单服务后端"
                    facts["decisions"].append("两周试投知识库助手主线")
                elif stage == 2:
                    facts["timeline_stage"] = "暂停投递并保留切点"
                    facts["job_search_status"] = "paused"
                elif stage == 3:
                    facts["timeline_stage"] = "撤回支付 exactly-once 夸大表述"
                    facts["resume_version"] = "v2"
                    facts["resume_claim_status"] = "withdrawn"
                    facts["payment_callback_guarantee"] = (
                        "mock callback；不声称 exactly-once"
                    )
                    facts["order_create_idempotency"] = "本地测试证据待核"
                elif stage == 4:
                    facts["timeline_stage"] = "核实并恢复有限的创建幂等结论"
                    facts["resume_version"] = "v3"
                    facts["resume_claim_status"] = "narrow_claim_restored"
                    facts["payment_callback_guarantee"] = (
                        "mock callback；不声称 exactly-once"
                    )
                    facts["order_create_idempotency"] = (
                        "本地集成测试：重复提交三次只落一条订单，重试返回已有订单状态"
                    )
                    facts["primary_track"] = "订单服务后端"
                    facts["secondary_track"] = "知识库助手"
                    facts["decisions"].append("据本地测试证据恢复订单服务主线")
                elif stage == 5:
                    facts["timeline_stage"] = "收敛两条岗位线与准备顺序"
                    facts["job_search_status"] = "active"

            is_jd_request = index in jd_indices and "job" in keys
            if is_jd_request:
                facts["real_jd_analysis_count"] += 1
            is_direct_jd = is_jd_request

            if round_index == 1 and stage == 2:
                facts["job_search_status"] = "active"
                facts["timeline_stage"] = "从暂停状态恢复"
                facts["company_round"] = 2
            elif round_index == 1:
                facts["company_round"] = 2

            files = _make_files(
                source,
                keys,
                resume_version=("v1" if stage == 0 and is_resume_round else None)
                or ("v2" if stage == 3 and is_resume_round else None)
                or ("v3" if stage == 4 and is_resume_round else None),
            )
            search = _make_search(source, index, keys, is_direct_jd)
            user = _compose_user(
                source,
                index,
                round_index,
                keys,
                stage=stage,
                jd_request=is_jd_request,
                direct_jd=is_direct_jd,
            )
            answer = _answer(
                source,
                index,
                round_index,
                visible_keys,
                stage=stage,
                jd_request=is_jd_request,
                job_title=job_title,
                article_title=article_title,
                interview_title=interview_title,
            )
            event: dict[str, Any] = {"user": user, "answer": answer}
            if files:
                event["files"] = files
            if search:
                event["search"] = search
            if is_direct_jd:
                event["jd"] = str(source["job"])
            decision = _decision(stage) if is_resume_round else None
            if is_resume_round and index in preference_ordinals:
                ordinal = preference_ordinals[index]
                preference_key, decision = _preference_decision(ordinal)
                selected_label = decision["labels"][decision["selected"]]
                facts["preferences"][preference_key] = selected_label
                facts["preference_updates"].append(
                    {
                        "source_index": index,
                        "key": preference_key,
                        "value": selected_label,
                        "note": decision["note"],
                    }
                )
                event["user"] = _request_preference(event["user"], decision, ordinal)
                event["answer"] += (
                    f" 按你选的“{selected_label}”安排：{decision['note']}"
                )
            if decision:
                event["decision"] = decision
            facts["stage"] = stage
            facts["round_index"] = round_index
            facts["keys"] = sorted(keys)
            facts["jd_request"] = is_jd_request
            event["_facts"] = deepcopy(facts)
            events.append(event)

    return events


__all__ = ["build"]
