"""Paid synthesis of fictional recruiting sources. No candidate data sent."""

import argparse
import asyncio
import json
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values
from openai import APIConnectionError, APIStatusError, AsyncOpenAI

ROOT = Path("dev/history-b")
MODEL = "gpt-6-luna"
COMPANIES = "栖桥 归帆 漫禾 沉星 映屿 远枫 辰渡 北隅 南棠 青汀 寻澜 予杉 澄鹿 竹涧 晴砚 原谷 绘途 雾屿 河棱 舟橙 海檐 凌萤 木鲸 林垣 夏霖 见山 轻雁 沙庭 凡舟 疏辰 景朔 弦岸 航禾 云砾 润桐 晓峰 山屿 江屿 辰锦 闻樱 尘光 镜禾 枫叶 松岚 白屿 鹊野 苔原 叠川".split()
DOMAINS = "冷链运输 票务预约 工业排产 智能客服 文档协作 跨境电商 航运调度 生鲜配送 仓库盘点 客服质检 知识检索 财务对账 供应链追踪 家居零售 物流路由 设备维修 差旅管理 教材出版 电影发行 食品溯源 园区班车 图书管理 智慧停车 电子签约 气象观测 会议字幕 程序评测 民宿管理 游戏运营 能耗监控 仓储机器人 图像归档 版权结算 智能制造 售后工单 职业教育 跨境订舱 旅游平台 招聘协作 仿真平台 建筑材料 商场导购 二手交易 视频转写 数据治理 教务排课 采购招标 卫星影像".split()
ROLES = [
    "Python 后端开发",
    "AI 应用研发",
    "数据平台工程",
    "测试开发",
    "搜索工程",
    "平台稳定性",
]
CITIES = "杭州 南京 上海 苏州 成都 深圳".split()
TOPICS = "接口并发和请求重试 多租户隔离与数据迁移 评测样本偏差和可解释性 异步任务与故障恢复 容量规划与慢查询 文本检索与版本回滚 上线验证与可观测性 批处理重跑和数据清洗 工作流中人工审核 缓存一致性与热点降级 高峰期调度与成本 跨团队协同与需求变更 离线索引构建和质量监控 类型约束和输入校验 事件乱序和时间窗口 附件解析与异常处理 验收标准与回归自动化".split()


def spec(i: int) -> dict:
    k = (i * 17 + i // 48 * 5) % 48
    return dict(
        company=COMPANIES[k] + "科技",
        domain=DOMAINS[k],
        city=CITIES[(k + i // 48) % 6],
        role=ROLES[(k + 2 * (i // 48)) % 6],
        topic=TOPICS[(i * 7 + i // 17) % 17],
        code=f"GR-{4100 + i * 7}",
        base=15 + (i * 7) % 13,
        days=(i * 5 + i // 7) % 4,
    )


def prompt(i: int, part: int) -> str:
    s = spec(i)
    context = f"""写独立虚构求职资料，自然简体中文。2026秋招，{s["company"]}，业务是{s["domain"]}，{s["city"]}团队招 2027 届{s["role"]}，编号{s["code"]}，税前月薪{s["base"]}–{s["base"] + 5}k，每周最多远程{s["days"]}天，工程主题为{s["topic"]}。不含真实个人信息、链接、联系方式。不要出现测试集、合成、提示词、‘以下是’之类说明，不输出思考过程。不要重复段落或套话。"""
    style = [
        "一线维护者的工程复盘，含量测表和日志",
        "内部技术分享整理稿，含同事问答与错误方案的讨论",
        "长篇专题案例，以产品迭代时间线为线索",
        "上线前的设计评审纪要，保留争议和备选案",
        "工程手册节选，含故障工单、样例和演练结果",
    ][i % 5]
    if part == 0:
        return (
            context
            + f"""直接写一篇该团队公开发布的深度技术文章，以{style}形式展开，具体到该岗位能接触的一个业务难题。正文约3000汉字，展示复杂边界、样例数据、接口字段、上线过程、试验结果及仍未解决的限制。风格和结构符合该行业。首行是标题。"""
        )
    if part == 1:
        return (
            context
            + """直接写两篇不同来源的网页原文。第一篇是企业校招官网职位详情和团队 FAQ，含清楚的岗位条件、职责、项目场景、加分项、面试流程，约1000汉字。第二篇是另一位应聘者第一人称的个人面经长文，约1800汉字，详细记下有来回追问的几道技术题、自己当时举的例子、答错的细节和事后复盘，不代表官方要求。两篇中间独占一行写 ---NEXT--- ，各自首行是标题。"""
        )
    return (
        context
        + """直接写一篇针对该岗位的校招训练营公开实战题及详细讲评，约2600汉字。结合业务设计一道工程题，给出多种真实输入输出样例，剖析容易忽略的边界、不同解法实现细节、压测和评分依据。首行是标题。"""
    )


async def generate(count: int, parts: list[int], workers: int, stride: int = 1) -> None:
    folder = ROOT / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    key = dotenv_values(".env.test", interpolate=False).get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("Missing test key")
    gate = asyncio.Semaphore(workers)
    async with AsyncOpenAI(
        api_key=key,
        base_url="https://api.openai.com/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=180
        ),
    ) as api:

        async def one(i: int, part: int):
            file = folder / f"{i:03}-{part}.json"
            if file.exists():
                return
            async with gate:
                for attempt in range(5):
                    try:
                        start = time.monotonic()
                        reply = await api.chat.completions.create(
                            model=MODEL,
                            reasoning_effort="low",
                            store=False,
                            max_completion_tokens=6200,
                            messages=[{"role": "user", "content": prompt(i, part)}],
                        )
                        choice = reply.choices[0]
                        content = choice.message.content or ""
                        if not reply.usage:
                            raise RuntimeError("Missing usage")
                        record = dict(
                            index=i,
                            part=part,
                            model=reply.model,
                            effort="low",
                            usage=reply.usage.model_dump(),
                            finish=choice.finish_reason,
                            seconds=round(time.monotonic() - start, 2),
                        )
                        with (ROOT / "usage.jsonl").open("a", encoding="utf8") as out:
                            print(json.dumps(record), file=out)
                        if choice.finish_reason != "stop" or len(content) < 900:
                            print("short", i, part, len(content), flush=True)
                            continue
                        tmp = file.with_suffix(".tmp")
                        tmp.write_text(
                            json.dumps(
                                dict(**record, source=spec(i), text=content),
                                ensure_ascii=False,
                            ),
                            encoding="utf8",
                        )
                        tmp.replace(file)
                        print(
                            "ok",
                            i,
                            part,
                            reply.usage.completion_tokens,
                            record["seconds"],
                            flush=True,
                        )
                        return
                    except (APIConnectionError, APIStatusError) as exc:
                        status = getattr(exc, "status_code", None)
                        print("retry", i, part, type(exc).__name__, status, flush=True)
                        if status in (400, 401, 403, 404):
                            raise RuntimeError(f"Service error {status}") from None
                        await asyncio.sleep(2**attempt)
                print("failed", i, part, flush=True)

        await asyncio.gather(
            *(one(i, p) for i in range(0, count, stride) for p in parts)
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument(
        "--parts", nargs="+", type=int, choices=[0, 1, 2], default=[0, 1]
    )
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--stride", type=int, default=1)
    args = parser.parse_args()
    asyncio.run(generate(args.count, args.parts, args.workers, args.stride))


__all__ = ["ROOT", "MODEL", "generate", "spec"]
