"""Request locale negotiation and translations for user-facing API messages."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

from fastapi import Request

Locale = Literal["zh-CN", "en-US"]
DEFAULT_LOCALE: Locale = "zh-CN"
SUPPORTED_LOCALES: tuple[Locale, Locale] = ("zh-CN", "en-US")


MESSAGES: dict[str, dict[Locale, str]] = {
    "catalogRefreshFailed": {
        "zh-CN": "模型目录更新失败，现有配置未受影响。请稍后重试。",
        "en-US": "Model catalog update failed. Your settings are unchanged. Please try again later.",
    },
    "searchEmpty": {
        "zh-CN": "未提取到可展示的搜索链接",
        "en-US": "No displayable search links were found",
    },
    "permissionDenied": {
        "zh-CN": "已拒绝本次调用。",
        "en-US": "This tool call was denied.",
    },
    "shellFailed": {
        "zh-CN": "Shell 命令执行失败。",
        "en-US": "Shell command failed.",
    },
    "shellCancelled": {
        "zh-CN": "Shell 命令已取消。",
        "en-US": "Shell command cancelled.",
    },
    "webToolFailed": {
        "zh-CN": "网页工具调用失败，请稍后重试。",
        "en-US": "The web tool failed. Please try again later.",
    },
    "notFound": {
        "zh-CN": "未找到请求的资源。",
        "en-US": "The requested resource was not found.",
    },
    "validation": {
        "zh-CN": "请求参数无效。",
        "en-US": "The request data is invalid.",
    },
    "modelSelectionRequired": {
        "zh-CN": "必须指定模型选择配置。",
        "en-US": "A model selection is required.",
    },
    "modelSelectionNotFound": {
        "zh-CN": "未找到模型选择配置：{id}",
        "en-US": "Model selection not found: {id}",
    },
    "modelProviderNotFound": {
        "zh-CN": "未找到模型供应商：{name}",
        "en-US": "Model provider not found: {name}",
    },
    "modelProviderUnsupported": {
        "zh-CN": "不支持该模型供应商类型。",
        "en-US": "The model provider type is not supported.",
    },
    "modelProviderAlreadyExists": {
        "zh-CN": "模型供应商已存在：{name}",
        "en-US": "Model provider already exists: {name}",
    },
    "modelSelectionAlreadyExists": {
        "zh-CN": "模型选择已存在：{name}",
        "en-US": "Model selection already exists: {name}",
    },
    "providerReferenced": {
        "zh-CN": "模型供应商仍被模型选择引用。",
        "en-US": "The model provider is still referenced by model selections.",
    },
    "chatHistoryNotFound": {
        "zh-CN": "未找到会话历史：{id}",
        "en-US": "Chat history not found: {id}",
    },
    "chatFileNotFound": {
        "zh-CN": "未找到聊天文件：{id}",
        "en-US": "Chat file not found: {id}",
    },
    "resumeNotFound": {
        "zh-CN": "未找到简历：{id}",
        "en-US": "Resume not found: {id}",
    },
    "resumeFileNotFound": {
        "zh-CN": "未找到简历原文件：{id}",
        "en-US": "Resume file not found: {id}",
    },
    "analysisNotFound": {
        "zh-CN": "未找到 JD 分析记录：{id}",
        "en-US": "JD analysis not found: {id}",
    },
    "attachmentMissing": {
        "zh-CN": "找不到附件原件，请重新上传。",
        "en-US": "The original attachment is missing. Upload it again.",
    },
    "attachmentUnavailable": {
        "zh-CN": "当前会话无法访问此附件。",
        "en-US": "This attachment is unavailable in the current chat.",
    },
    "attachmentArguments": {
        "zh-CN": "附件读取参数无效。",
        "en-US": "Invalid attachment read parameters.",
    },
    "attachmentRange": {
        "zh-CN": "附件读取范围无效。",
        "en-US": "Invalid attachment range.",
    },
    "attachmentUnsupported": {
        "zh-CN": "当前模型或接口不支持此类媒体输入。",
        "en-US": "The current model or API does not support this media input.",
    },
    "attachmentLimit": {
        "zh-CN": "读取范围过大，需要分段读取附件。",
        "en-US": "The requested range is too large. Read the attachment in smaller parts.",
    },
    "mediaReadFailed": {
        "zh-CN": "无法解码媒体附件，请检查文件格式。",
        "en-US": "The media attachment could not be decoded. Check the file format.",
    },
    "attachmentReadFailed": {
        "zh-CN": "无法读取附件，请重试。",
        "en-US": "Could not read the attachment. Try again.",
    },
    "pastePageNotDelivered": {
        "zh-CN": "本次读取的粘贴文本未送达模型。",
        "en-US": "The pasted text did not reach the model.",
    },
    "attachmentContextBudget": {
        "zh-CN": "剩余模型上下文不足，无法读取此段附件。",
        "en-US": "There is not enough model context to read this part of the attachment.",
    },
    "chatTextPreviewFailed": {
        "zh-CN": "无法解码此文本附件，请下载原件查看。",
        "en-US": "Could not decode this text attachment. Download the original to open it.",
    },
    "mediaSize": {
        "zh-CN": "每个音频或视频文件不能超过 512 MiB。",
        "en-US": "Media exceeds 512 MiB.",
    },
    "imageInvalid": {
        "zh-CN": "图片无法解码，请检查文件格式。",
        "en-US": "The image could not be decoded. Check the file format.",
    },
    "mediaInvalid": {
        "zh-CN": "音视频文件已损坏或编码不受支持。",
        "en-US": "Invalid or unsupported audio or video file.",
    },
    "pasteIndexInvalid": {
        "zh-CN": "粘贴内容对应的文件序号无效或重复。",
        "en-US": "Pasted file indices are invalid or duplicated.",
    },
    "pasteInvalid": {
        "zh-CN": "粘贴的内容必须是 UTF-8 编码的 .txt 文件。",
        "en-US": "Pasted text must be a UTF-8 .txt file.",
    },
    "emptyFile": {
        "zh-CN": "上传的文件为空。",
        "en-US": "The uploaded file is empty.",
    },
    "filenameRequired": {
        "zh-CN": "必须提供上传文件名。",
        "en-US": "An uploaded file name is required.",
    },
    "unsupportedResumeFile": {
        "zh-CN": "不支持的简历文件类型。",
        "en-US": "The resume file type is not supported.",
    },
    "unsupportedChatFile": {
        "zh-CN": "不支持的聊天文件类型。",
        "en-US": "The chat file type is not supported.",
    },
    "unsupportedPreview": {
        "zh-CN": "不支持预览此文件类型。",
        "en-US": "This file type cannot be previewed.",
    },
    "fileProcessing": {
        "zh-CN": "文件处理失败。",
        "en-US": "The file could not be processed.",
    },
    "invalidResume": {
        "zh-CN": "简历内容无效。",
        "en-US": "The resume content is invalid.",
    },
    "invalidJd": {
        "zh-CN": "JD 输入无效。",
        "en-US": "The JD input is invalid.",
    },
    "jdOcrFailed": {
        "zh-CN": "岗位描述截图识别失败，请上传清晰的截图或直接输入文本。",
        "en-US": "Could not read the job description screenshot using OCR.",
    },
    "jdOcrEmpty": {
        "zh-CN": "未从岗位描述截图中识别出有效文字，请上传清晰的截图或直接输入文本。",
        "en-US": "OCR found no readable text in the job description screenshot.",
    },
    "selectionRequired": {
        "zh-CN": "必须提供 selection_id。",
        "en-US": "selection_id is required.",
    },
    "threadIdRequired": {
        "zh-CN": "使用该命令时必须提供 thread_id。",
        "en-US": "thread_id is required for this command.",
    },
    "choiceRequired": {
        "zh-CN": "使用 query 命令时必须提供 choice。",
        "en-US": "choice is required for a query command.",
    },
    "modelLoadFailed": {
        "zh-CN": "模型加载失败。",
        "en-US": "The model could not be loaded.",
    },
    "modelCallFailed": {
        "zh-CN": "模型调用失败。",
        "en-US": "The model call failed.",
    },
    "contextBusy": {
        "zh-CN": "该会话正在处理其他操作，请稍后重试。",
        "en-US": "Conversation is busy. Try again later.",
    },
    "contextDisabled": {
        "zh-CN": "上下文压缩已关闭。",
        "en-US": "Context compaction is disabled.",
    },
    "contextMissing": {"zh-CN": "未找到会话记录。", "en-US": "Chat history not found."},
    "contextThinking": {
        "zh-CN": "思考设置无效。",
        "en-US": "Invalid thinking override.",
    },
    "contextFixed": {
        "zh-CN": "常驻指令、工具和附件清单已占满可用空间，请减少工具或改用更大窗口的主模型。",
        "en-US": "Fixed instructions, tools and attachment references leave no room. Reduce tools or select a larger main model.",
    },
    "contextLoop": {
        "zh-CN": "连续回查相同内容且没有进展，请调整请求后重试。",
        "en-US": "Repeated reads made no progress. Refine the request and retry.",
    },
    "contextRetry": {
        "zh-CN": "未能生成有效且足够短的摘要，请重试或更换摘要模型。",
        "en-US": "Could not produce a short enough usable handoff. Retry or change the summary model.",
    },
    "contextChanged": {
        "zh-CN": "会话或附件访问权限已变更，请检查附件后重试。",
        "en-US": "Conversation or attachment access changed. Check the files and retry.",
    },
    "contextCompactionFailed": {
        "zh-CN": "上下文压缩失败：{detail}",
        "en-US": "Context compaction failed: {detail}",
    },
    "contextInputTooLarge": {
        "zh-CN": "当前输入超出模型可用容量，请调整模型或安全余量。",
        "en-US": "The input exceeds available capacity. Check the model and safety margin.",
    },
    "contextBudgetInvalid": {
        "zh-CN": "模型上下文预算无效，请检查窗口、输出上限、预留和压缩水位。",
        "en-US": "The model context budget is invalid. Check the window, output limit, reserve, and compaction watermarks.",
    },
    "contextBudgetInvalidFor": {
        "zh-CN": "模型 {model} 的上下文预算无效。请在模型设置中检查容量、输出上限和安全余量。",
        "en-US": "The context budget for {model} is invalid. Check capacity, the output limit, and the safety margin in model settings.",
    },
    "contextToolExchangeInvalid": {
        "zh-CN": "历史工具调用与结果无法正确配对，模型请求已停止。",
        "en-US": "The model request stopped because historical tool calls and results could not be matched.",
    },
    "contextSummaryCapacity": {
        "zh-CN": "摘要模型的上下文窗口无法容纳这次摘要请求。请选择输入容量更大的摘要模型。",
        "en-US": "The summary request exceeds the summary model's context window. Choose a summary model with a larger input capacity.",
    },
    "contextSummaryCapacityFor": {
        "zh-CN": "这次摘要请求超出了模型 {model} 的可用输入容量。请选择输入容量更大的摘要模型。",
        "en-US": "The summary request exceeds the input capacity of {model}. Choose a summary model with a larger input capacity.",
    },
    "contextSummaryOutputLimit": {
        "zh-CN": "无法为摘要模型应用足够的生成额度，请检查压缩配置和摘要模型的输出设置。",
        "en-US": "A sufficient generation limit could not be applied. Check the compaction and summary model output settings.",
    },
    "modelRetry": {
        "zh-CN": "模型调用失败，正在重试（第 {attempt}/{max_attempts} 次）。",
        "en-US": "The model call failed; retrying (attempt {attempt}/{max_attempts}).",
    },
    "agentInterrupted": {
        "zh-CN": "Agent 已中断。",
        "en-US": "The Agent was interrupted.",
    },
    "resumeExtractionFailed": {
        "zh-CN": "简历解析失败。",
        "en-US": "Resume parsing failed.",
    },
    "jdAnalysisFailed": {
        "zh-CN": "JD 分析失败。",
        "en-US": "JD analysis failed.",
    },
    "progressResumeStart": {
        "zh-CN": "开始解析简历。",
        "en-US": "Starting resume parsing.",
    },
    "progressResumeText": {
        "zh-CN": "已提取简历文本。",
        "en-US": "Extracted resume text.",
    },
    "progressResumeTextValidated": {
        "zh-CN": "已验证提取的简历文本。",
        "en-US": "Validated extracted resume text.",
    },
    "progressResumeOcrFallback": {
        "zh-CN": "正在回退到 OCR 文本提取。",
        "en-US": "Falling back to OCR text extraction.",
    },
    "progressResumeOcrText": {
        "zh-CN": "已使用 OCR 提取简历文本。",
        "en-US": "Extracted resume text with OCR.",
    },
    "progressResumePreview": {
        "zh-CN": "已将简历转换为预览图片。",
        "en-US": "Converted the resume to preview images.",
    },
    "progressResumeSections": {
        "zh-CN": "正在提取简历章节。",
        "en-US": "Extracting resume sections.",
    },
    "progressResumeSectionsDone": {
        "zh-CN": "已提取简历章节。",
        "en-US": "Extracted resume sections.",
    },
    "progressResumeFacts": {
        "zh-CN": "正在提取简历章节中的事实。",
        "en-US": "Extracting facts from resume sections.",
    },
    "progressResumeComplete": {
        "zh-CN": "简历解析完成。",
        "en-US": "Completed resume parsing.",
    },
    "progressJdStart": {
        "zh-CN": "正在准备 JD 输入。",
        "en-US": "Preparing JD source inputs.",
    },
    "progressJdPrepared": {
        "zh-CN": "JD 输入已准备完成。",
        "en-US": "Prepared JD source inputs.",
    },
    "progressJdText": {
        "zh-CN": "已从标记工具提取 JD 文本。",
        "en-US": "Extracted JD text from marker tool.",
    },
    "progressJdStructure": {
        "zh-CN": "正在提取 JD 结构。",
        "en-US": "Starting JD structure extraction.",
    },
    "progressJdStructureDone": {
        "zh-CN": "JD 结构提取完成。",
        "en-US": "Extracted JD structure.",
    },
    "progressJdFacts": {
        "zh-CN": "正在提取 JD 需求块中的事实。",
        "en-US": "Extracting facts from JD blocks.",
    },
    "progressJdBlockFacts": {
        "zh-CN": "正在提取 JD 需求块事实。",
        "en-US": "Extracting JD block facts.",
    },
    "progressJdComplete": {
        "zh-CN": "JD 分析完成。",
        "en-US": "Completed JD analysis.",
    },
    "progressJdCompleteNoBlocks": {
        "zh-CN": "JD 分析完成（没有需求块）。",
        "en-US": "Completed JD analysis (no blocks).",
    },
    "progressJdExtractionFailed": {
        "zh-CN": "JD 提取失败。",
        "en-US": "JD extraction failed.",
    },
}


def resolve_locale(value: str | None) -> Locale:
    """Resolve a request header value, falling back to Simplified Chinese."""

    if not value:
        return DEFAULT_LOCALE

    candidates: list[tuple[float, int, str]] = []
    for index, raw_item in enumerate(value.split(",")):
        item = raw_item.strip()
        if not item:
            continue
        parts = [part.strip() for part in item.split(";")]
        language = parts[0].lower()
        quality = 1.0
        for parameter in parts[1:]:
            name, separator, raw_quality = parameter.partition("=")
            if name.lower() == "q" and separator:
                try:
                    quality = float(raw_quality)
                except ValueError:
                    quality = 0.0
        if quality <= 0:
            continue
        candidates.append((quality, -index, language))

    for _, _, language in sorted(candidates, reverse=True):
        if language == "en-us" or language.startswith("en-") or language == "en":
            return "en-US"
        if language == "zh-cn" or language.startswith("zh-") or language == "zh":
            return "zh-CN"

    return DEFAULT_LOCALE


def request_locale(request: Request) -> Locale:
    locale = getattr(request.state, "locale", None)
    if locale in SUPPORTED_LOCALES:
        return locale
    return resolve_locale(request.headers.get("Accept-Language"))


def translate(key: str, locale: Locale = DEFAULT_LOCALE, **params: Any) -> str:
    """Return a translated message and interpolate only server-owned values."""

    message = MESSAGES.get(key, {}).get(locale) or MESSAGES.get(key, {}).get(
        DEFAULT_LOCALE
    )
    if message is None:
        return key
    return message.format(**params)


def localize_model_retry_detail(
    error: Any,
    locale: Locale = DEFAULT_LOCALE,
    *,
    attempt: Any,
    max_attempts: Any,
) -> str:
    """Localize retry status while preserving the provider's technical detail."""

    message = translate(
        "modelRetry",
        locale,
        attempt=attempt or 0,
        max_attempts=max_attempts or 0,
    )
    raw_error = str(error).strip() if error is not None else ""
    return f"{message} {raw_error}" if raw_error else message


def _suffix(raw: str, marker: str) -> str:
    return raw.split(marker, 1)[1].strip()


_RUN_ERROR_KEYS: Mapping[str, str] = {
    "Could not read the job description screenshot using OCR.": "jdOcrFailed",
    "OCR found no readable text in the job description screenshot.": "jdOcrEmpty",
    "Conversation is busy. Try again later.": "contextBusy",
    "Context compaction is disabled.": "contextDisabled",
    "Chat history not found.": "contextMissing",
    "Invalid thinking override.": "contextThinking",
    "Analysis was cancelled.": "analysisCancelled",
    "Analysis was superseded by a newer job.": "analysisSuperseded",
    "Backend stopped; analysis was interrupted.": "analysisInterrupted",
    "Resume analysis is already processing.": "analysisBusy",
    "Provide exactly one of resume_id or file_id.": "analysisResumeSource",
    "Resume ID must be positive.": "analysisPositiveId",
    "A model selection is required for analysis.": "modelSelectionRequired",
    "Analysis service is shutting down.": "analysisInterrupted",
    "Analysis ended without a result.": "analysisInterrupted",
    "JD text, source URL, or at least one image is required.": "jdSourceRequired",
    "This run is no longer active.": "runInactive",
    "User input is required. Use the interactive chat endpoint.": "interactiveEndpointRequired",
    "Too many pending input requests.": "pendingInputLimit",
    "This input request is no longer available.": "inputUnavailable",
    "Invalid permission decision.": "invalidPermissionDecision",
    "Invalid query answer.": "invalidQueryAnswer",
    "Invalid query request.": "invalidQueryRequest",
    "Invalid query note.": "invalidQueryNote",
    "Only retry is accepted for this request.": "retryOnly",
    "A different answer was already submitted.": "answerConflict",
    "This input request has expired.": "inputExpired",
    "The idempotency key was used for a different request.": "idempotencyConflict",
    "This conversation cannot accept a new run.": "conversationUnavailable",
    "The conversation queue is full.": "conversationQueueFull",
    "Chat run not found.": "runNotFound",
    "Backend stopped; execution cannot be resumed.": "backendStoppedActive",
    "Backend stopped before execution.": "backendStoppedQueued",
    "Invalid idempotency key.": "invalidIdempotencyKey",
    "User input timed out.": "inputTimedOut",
    "Chat execution failed. See server logs for details.": "runExecutionFailed",
    "Checkpoint finalization failed.": "checkpointFinalizationFailed",
    "Run was cancelled.": "runCancelled",
    "Execution ended; the tool result is unknown.": "toolResultUnknown",
    "The result of this run is no longer available.": "runResultUnavailable",
}

MESSAGES.update(
    {
        "analysisCancelled": {
            "zh-CN": "分析已取消。",
            "en-US": "Analysis was cancelled.",
        },
        "analysisSuperseded": {
            "zh-CN": "此分析已被新任务替代。",
            "en-US": "Analysis was superseded by a newer job.",
        },
        "analysisInterrupted": {
            "zh-CN": "后端已退出，分析已中断。",
            "en-US": "Backend stopped; analysis was interrupted.",
        },
        "analysisBusy": {
            "zh-CN": "此简历正在分析中，请等待当前任务完成。",
            "en-US": "This resume is already being analyzed. Wait for the current task to finish.",
        },
        "analysisResumeSource": {
            "zh-CN": "请在 resume_id 和 file_id 中提供且仅提供一个。",
            "en-US": "Provide exactly one of resume_id or file_id.",
        },
        "analysisPositiveId": {
            "zh-CN": "简历 ID 必须为正数。",
            "en-US": "Resume ID must be positive.",
        },
        "jdSourceRequired": {
            "zh-CN": "必须提供 JD 文本、来源 URL 或至少一张图片。",
            "en-US": "JD text, source URL, or at least one image is required.",
        },
        "runInactive": {
            "zh-CN": "此次运行已结束。",
            "en-US": "This run is no longer active.",
        },
        "interactiveEndpointRequired": {
            "zh-CN": "此操作需要用户输入，请使用交互式聊天入口。",
            "en-US": "User input is required. Use the interactive chat endpoint.",
        },
        "pendingInputLimit": {
            "zh-CN": "待回答问题已达到上限。",
            "en-US": "Too many pending input requests.",
        },
        "inputUnavailable": {
            "zh-CN": "此问题已失效，无法提交答案。",
            "en-US": "This input request is no longer available.",
        },
        "invalidPermissionDecision": {
            "zh-CN": "请仅提交批准或拒绝本次调用的决定。",
            "en-US": "Submit only an approval or denial for this call.",
        },
        "invalidQueryAnswer": {
            "zh-CN": "请选择有效选项或填写答案，并遵守单选或多选要求。",
            "en-US": "Choose valid options or enter an answer, following the single or multiple selection mode.",
        },
        "invalidQueryRequest": {
            "zh-CN": "问题必须包含至少两个有效且标识唯一的选项，并指定单选或多选。",
            "en-US": "A question must specify single or multiple mode and at least two valid options with unique IDs.",
        },
        "invalidQueryNote": {
            "zh-CN": "补充说明格式无效。",
            "en-US": "Invalid query note.",
        },
        "retryOnly": {
            "zh-CN": "此请求仅接受重试操作。",
            "en-US": "Only retry is accepted for this request.",
        },
        "answerConflict": {
            "zh-CN": "此问题已提交其他答案。",
            "en-US": "A different answer was already submitted.",
        },
        "inputExpired": {
            "zh-CN": "此问题已过期。",
            "en-US": "This input request has expired.",
        },
        "idempotencyConflict": {
            "zh-CN": "此提交标识已用于不同的请求。",
            "en-US": "The idempotency key was used for a different request.",
        },
        "conversationUnavailable": {
            "zh-CN": "此会话当前无法接受新消息。",
            "en-US": "This conversation cannot accept a new run.",
        },
        "conversationQueueFull": {
            "zh-CN": "此会话的排队消息已达到上限。",
            "en-US": "The conversation queue is full.",
        },
        "runNotFound": {"zh-CN": "未找到此次运行。", "en-US": "Chat run not found."},
        "backendStoppedActive": {
            "zh-CN": "后端已退出，无法恢复此次执行。",
            "en-US": "Backend stopped; execution cannot be resumed.",
        },
        "backendStoppedQueued": {
            "zh-CN": "后端在开始执行前已退出。",
            "en-US": "Backend stopped before execution.",
        },
        "invalidIdempotencyKey": {
            "zh-CN": "提交标识无效。",
            "en-US": "Invalid idempotency key.",
        },
        "inputTimedOut": {
            "zh-CN": "等待用户输入已超时。",
            "en-US": "User input timed out.",
        },
        "runExecutionFailed": {
            "zh-CN": "聊天执行失败，请查看服务端日志。",
            "en-US": "Chat execution failed. See server logs for details.",
        },
        "checkpointFinalizationFailed": {
            "zh-CN": "会话状态收尾失败，请删除会话后重试。",
            "en-US": "Checkpoint finalization failed.",
        },
        "runCancelled": {"zh-CN": "此次运行已取消。", "en-US": "Run was cancelled."},
        "toolResultUnknown": {
            "zh-CN": "执行已结束，工具结果未知。",
            "en-US": "Execution ended; the tool result is unknown.",
        },
        "runResultUnavailable": {
            "zh-CN": "无法可靠读取此次运行的结果。",
            "en-US": "The result of this run is no longer available.",
        },
    }
)

MESSAGES["legacyChatCommand"] = {
    "zh-CN": "旧版回答接口已停用，请通过运行的问题回答接口提交。",
    "en-US": "Legacy query/retry commands are no longer supported. Submit answers through the run input endpoint.",
}


def localize_error(error: BaseException | str, locale: Locale = DEFAULT_LOCALE) -> str:
    """Translate known errors while preserving unknown technical diagnostics."""
    message = _known_error_message(error, locale)
    return message if message is not None else str(error)


def _known_error_message(
    error: BaseException | str, locale: Locale = DEFAULT_LOCALE
) -> str | None:
    """Translate known application errors without rewriting unknown technical details."""

    raw = str(error)
    if raw.startswith("Value error, "):
        raw = raw.removeprefix("Value error, ")
    model_option_messages = {
        "The provider type is incompatible with existing model selections; update or remove them first.": "提供商类型与已有模型配置不兼容，请先调整或移除关联的模型配置。",
        "API mode is only supported by OpenAI and OpenAI Compatible providers": "只有 OpenAI 和 OpenAI 兼容提供商支持选择 API 接口",
        "Thinking control is not supported by this provider": "该提供商不支持所选思考参数类型",
        "Invalid thinking token budget": "思考 token 预算无效",
        "Anthropic budget requires max_tokens greater than the budget": "Anthropic 的输出 token 上限必须大于思考预算",
        "Invalid thinking value": "思考设置的值无效",
        "chat_completions_output_limit_field is only supported for OpenAI Compatible models": "只有 OpenAI 兼容模型支持 chat_completions_output_limit_field",
        "chat_completions_output_limit_field must be max_tokens or max_completion_tokens": "chat_completions_output_limit_field 必须为 max_tokens 或 max_completion_tokens",
        "Credentials cannot be stored in advanced parameters": "高级参数中不能保存凭据",
        "max_tokens is managed by the Anthropic budget setting": "Anthropic 思考预算模式的输出上限由专门的设置管理",
        "Google advanced parameters contain managed fields": "Google 高级参数包含由应用管理的字段",
        "generationConfig must be an object": "generationConfig 必须是 JSON 对象",
        "Specify generationConfig only once": "generationConfig 只能指定一次",
    }
    if raw in model_option_messages:
        return model_option_messages[raw] if locale == "zh-CN" else raw
    marker = "Advanced parameters conflict with managed fields: "
    if raw.startswith(marker):
        return (
            "高级参数与应用管理的字段冲突：" if locale == "zh-CN" else marker
        ) + raw.removeprefix(marker)
    if raw in {
        "reasoning contains managed request fields",
        "output_config contains managed request fields",
        "text contains managed request fields",
    }:
        return (
            f"{raw.split()[0]} 包含由应用管理的请求字段" if locale == "zh-CN" else raw
        )
    run_error_key = _RUN_ERROR_KEYS.get(raw)
    if run_error_key is not None:
        return translate(run_error_key, locale)
    if raw.startswith("Legacy query/retry commands"):
        return translate("legacyChatCommand", locale)
    name = error.__class__.__name__ if isinstance(error, BaseException) else ""
    lowered = raw.lower()

    if raw in {"Not Found", "404 Not Found"}:
        return translate("notFound", locale)

    for marker, key, parameter in (
        ("Invalid model context budget for ", "contextBudgetInvalidFor", "model"),
        (
            "The summary input exceeds the summary model's context capacity for ",
            "contextSummaryCapacityFor",
            "model",
        ),
        ("Model selection not found:", "modelSelectionNotFound", "id"),
        ("Model provider not found:", "modelProviderNotFound", "name"),
        ("Model provider already exists:", "modelProviderAlreadyExists", "name"),
        ("Model selection already exists:", "modelSelectionAlreadyExists", "name"),
        ("Chat history not found:", "chatHistoryNotFound", "id"),
        ("Chat file not found:", "chatFileNotFound", "id"),
        ("Resume file not found:", "resumeFileNotFound", "id"),
        ("Resume not found:", "resumeNotFound", "id"),
        ("JD analysis not found:", "analysisNotFound", "id"),
        ("Job description analysis not found:", "analysisNotFound", "id"),
    ):
        if raw.startswith(marker):
            return translate(key, locale, **{parameter: _suffix(raw, marker)})

    if "still referenced by model selections" in lowered:
        return translate("providerReferenced", locale)
    if (
        "unsupported provider value" in lowered
        or name == "UnsupportedModelProviderError"
    ):
        return translate("modelProviderUnsupported", locale)
    if "selection_id is required" in lowered:
        return translate("selectionRequired", locale)
    if locale == "zh-CN":
        if limit := re.fullmatch(
            r"The requested output limit (\d+) exceeds the model maximum of (\d+)\.",
            raw,
        ):
            return f"请求的输出上限 {limit[1]} 超过了模型最大输出量 {limit[2]}。"
        if limit := re.fullmatch(
            r"The output limit must be at least (\d+) for the selected API\.", raw
        ):
            return f"所选 API 的输出上限至少为 {limit[1]}。"
        if raw.endswith("must be a positive integer when configured."):
            return (
                raw.removesuffix(" must be a positive integer when configured.")
                + " 必须是正整数。"
            )
        if raw == "max_tokens must exceed the Anthropic thinking budget.":
            return "max_tokens 必须大于 Anthropic 的思考预算。"
    if raw.startswith("Context compaction failed:"):
        marker = "Context compaction failed:"
        return translate(
            "contextCompactionFailed",
            locale,
            detail=localize_error(_suffix(raw, marker), locale),
        )
    if "media exceeds 512 mib" in lowered:
        return translate("mediaSize", locale)
    if "invalid image file" in lowered:
        return translate("imageInvalid", locale)
    if "invalid audio or video file" in lowered:
        return translate("mediaInvalid", locale)
    if raw == "Invalid pasted file indices.":
        return translate("pasteIndexInvalid", locale)
    if raw == "Pasted text must be a UTF-8 .txt file.":
        return translate("pasteInvalid", locale)
    if raw == "Could not decode the chat text attachment.":
        return translate("chatTextPreviewFailed", locale)
    if "uploaded chat file is empty" in lowered or "uploaded file is empty" in lowered:
        return translate("emptyFile", locale)
    if "uploaded file name is required" in lowered:
        return translate("filenameRequired", locale)
    if "legacy .doc files are not supported" in lowered:
        key = "unsupportedChatFile" if "chat" in lowered else "unsupportedResumeFile"
        return translate(key, locale)
    if "unsupported resume file type" in lowered or "unsupported resume" in lowered:
        return translate("unsupportedResumeFile", locale)
    if "unsupported chat file type" in lowered or "unsupported chat" in lowered:
        return translate("unsupportedChatFile", locale)
    if "unsupported injection mode" in lowered or "could not be processed" in lowered:
        return translate("fileProcessing", locale)
    if "preview" in lowered and ("not found" in lowered or "unsupported" in lowered):
        return translate("unsupportedPreview", locale)
    if name == "ChatFileProcessingError":
        return translate("fileProcessing", locale)
    if name in {
        "ResumeParsingError",
        "ResumePreviewDependencyError",
        "ResumePreviewConversionError",
    }:
        return translate("fileProcessing", locale)
    if name == "ChatModelLoadError" or "model selection is required to load" in lowered:
        return translate("modelLoadFailed", locale)
    if (
        name in {"ModelCallExecutionError", "ChatModelLoadError"}
        or "model call failed" in lowered
    ):
        return translate("modelCallFailed", locale)
    if name in {
        "ResumeValidationError",
        "ValidationError",
        "ModelSelectionValidationError",
    }:
        return translate("validation", locale)
    if name == "JobDescriptionAnalysisValidationError":
        return translate("invalidJd", locale)
    if name == "NotAResumeError":
        return translate("invalidResume", locale)
    if name.startswith("UnsupportedResumePreview"):
        return translate("unsupportedPreview", locale)
    if name.startswith("UnsupportedResume"):
        return translate("unsupportedResumeFile", locale)
    if name.startswith("UnsupportedChat"):
        return translate("unsupportedChatFile", locale)
    if name.endswith("NotFoundError"):
        return translate("notFound", locale)

    return None


_PROGRESS_EXACT_KEYS: Mapping[str, str] = {
    "Starting resume extraction.": "progressResumeStart",
    "Extracted resume text.": "progressResumeText",
    "Validated extracted resume text.": "progressResumeTextValidated",
    "Falling back to OCR text extraction.": "progressResumeOcrFallback",
    "Extracted resume text with OCR.": "progressResumeOcrText",
    "Converted resume document to preview images.": "progressResumePreview",
    "Extracting resume sections.": "progressResumeSections",
    "Extracted resume sections.": "progressResumeSectionsDone",
    "Extracting facts from resume sections.": "progressResumeFacts",
    "Updated resume fact extraction progress.": "progressResumeFacts",
    "Completed resume extraction.": "progressResumeComplete",
    "Preparing JD source inputs.": "progressJdStart",
    "Prepared JD source inputs.": "progressJdPrepared",
    "Extracted JD text from marker tool.": "progressJdText",
    "Starting JD structure extraction.": "progressJdStructure",
    "Extracted JD structure.": "progressJdStructureDone",
    "Extracting facts from JD blocks.": "progressJdFacts",
    "Extracting JD block facts.": "progressJdBlockFacts",
    "Completed JD analysis.": "progressJdComplete",
    "Completed JD analysis (no blocks).": "progressJdCompleteNoBlocks",
    "JD extraction failed.": "progressJdExtractionFailed",
    "JD extraction failed: missing marker tool call.": "progressJdExtractionFailed",
    "JD extraction failed: invalid marker tool result.": "progressJdExtractionFailed",
}


def localize_progress_message(message: Any, locale: Locale = DEFAULT_LOCALE) -> Any:
    """Translate known workflow progress messages while preserving model/user text."""

    if not isinstance(message, str):
        return message
    key = _PROGRESS_EXACT_KEYS.get(message)
    if key:
        return translate(key, locale)

    match = re.fullmatch(r"Extracting facts from section: (.*)", message)
    if match:
        if locale == "en-US":
            return message
        return f"正在提取章节「{match.group(1)}」中的事实。"
    match = re.fullmatch(r"Extracted facts from section: (.*)", message)
    if match:
        if locale == "en-US":
            return message
        return f"已提取章节「{match.group(1)}」中的事实。"
    match = re.fullmatch(r"Failed to extract facts from section: (.*)", message)
    if match:
        if locale == "en-US":
            return message
        return f"提取章节「{match.group(1)}」中的事实失败。"

    return message


def localize_validation_message(message: str, locale: Locale) -> str:
    """Keep field locations/types while translating common Pydantic wording."""

    query_message = message.removeprefix("Value error, ")
    if query_message in {"Invalid query answer.", "Invalid query request."}:
        return localize_error(query_message, locale)
    if locale == "en-US":
        return message
    lowered = message.lower()
    if "thread_id is required" in lowered:
        return translate("threadIdRequired", locale)
    if "choice is required" in lowered:
        return translate("choiceRequired", locale)
    if "selection_id is required" in lowered:
        return translate("selectionRequired", locale)
    if "field required" in lowered or "missing" in lowered:
        return "此字段为必填项。"
    if "input should be a valid integer" in lowered:
        return "请输入有效的整数。"
    if "input should be a valid string" in lowered:
        return "请输入有效的文本。"
    if "input should be a valid boolean" in lowered:
        return "请输入有效的布尔值。"
    if "string should have at least" in lowered:
        return "文本长度不足。"
    if "string should have at most" in lowered:
        return "文本长度超出限制。"
    return translate("validation", locale)


def public_run_error(
    error: BaseException | str, locale: Locale = DEFAULT_LOCALE
) -> str:
    """Expose known domain errors; retain unknown diagnostics only in server logs."""
    raw = str(error)
    from exceptions.agent import ModelRequestConfigurationError

    if isinstance(error, ModelRequestConfigurationError):
        prefix = (
            "模型请求配置错误，请检查模型设置"
            if locale == "zh-CN"
            else "Model request configuration error; check model settings"
        )
        return f"{prefix}: {raw}"
    if raw in _RUN_ERROR_KEYS or raw.startswith(
        ("Model selection not found:", "Chat file not found:")
    ):
        return localize_error(raw, locale)
    if isinstance(error, TimeoutError):
        return localize_error("User input timed out.", locale)
    if raw.startswith("Context compaction failed:"):
        reason = _suffix(raw, "Context compaction failed:")
        if reason.startswith(
            (
                "Invalid model context budget for ",
                "The summary input exceeds the summary model's context capacity for ",
            )
        ):
            return localize_error(raw, locale)
        key = next(
            (
                key
                for prefix, key in (
                    ("Model input exceeds the hard limit", "contextInputTooLarge"),
                    ("Fixed context", "contextFixed"),
                    ("Summary rejected", "contextRetry"),
                    ("Summary generation failed", "contextRetry"),
                    ("Repeated retrieval", "contextLoop"),
                    ("Context changed", "contextChanged"),
                    ("Attachment access", "contextChanged"),
                    ("Invalid model context budget", "contextBudgetInvalid"),
                    ("Invalid tool exchange", "contextToolExchangeInvalid"),
                    ("The summary input exceeds", "contextSummaryCapacity"),
                    ("The summary model output limit", "contextSummaryOutputLimit"),
                    (
                        "Cannot apply the summary output limit",
                        "contextSummaryOutputLimit",
                    ),
                )
                if reason.startswith(prefix)
            ),
            None,
        )
        return translate(
            "contextCompactionFailed",
            locale,
            detail=translate(key, locale)
            if key
            else localize_error(
                "Chat execution failed. See server logs for details.", locale
            ),
        )
    localized = _known_error_message(error, locale)
    if localized is not None:
        return localized
    return localize_error("Chat execution failed. See server logs for details.", locale)


__all__ = [
    "DEFAULT_LOCALE",
    "Locale",
    "MESSAGES",
    "SUPPORTED_LOCALES",
    "localize_error",
    "public_run_error",
    "localize_model_retry_detail",
    "localize_progress_message",
    "localize_validation_message",
    "request_locale",
    "resolve_locale",
    "translate",
]
