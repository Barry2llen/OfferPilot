// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import ToolCallCard from "./tool-call-card";
import ChatMessage from "./chat-message";
import { beginChat, createChatState, mapChatHistory, reduceChatEvent } from "@/app/lib/chat/adapter";
import i18n from "@/app/lib/i18n";

afterEach(cleanup);

it("keeps failed shell commands and both streams readable after reopening history", async () => {
  await i18n.changeLanguage("en-US");
  const output = { command: "echo hello", cwd: "/tmp/中文 path", stdout: "hello", stderr: "warning", duration_ms: 534, truncated: true, error: "timeout" };
  const { state } = mapChatHistory([{ role: "tool", type: "tool", name: "shell", status: "error", content: output, tool_call_id: "sh" }], createChatState());
  render(<ChatMessage message={state.messages[0]} />);
  fireEvent.click(screen.getByRole("button", { name: /Timed out/ }));
  expect(screen.getByText("warning")).toBeTruthy();
  expect(screen.getByText("hello")).toBeTruthy();
  expect(screen.getByText(output.cwd)).toBeTruthy();
  expect(screen.getByText("534 ms")).toBeTruthy();
  expect(screen.getByText("Output truncated to the beginning and end")).toBeTruthy();
});

describe("query answer history", () => {
  it("renders a free-text-only answer and its separate note", async () => {
    await i18n.changeLanguage("en-US");
    render(<ToolCallCard defaultExpanded entry={{
      name: "query", status: "success", toolCallId: "free-text",
      output: { question: "Choose next steps", selected_options: [], free_text: "Only free text", note: "Separate note" },
    }} />);
    expect(document.body.textContent).toContain("Only free text");
    expect(document.body.textContent).toContain("Separate note");
  });

  it.each(["zh-CN", "en-US"])("renders complete dynamic answers in %s", async (locale) => {
    await i18n.changeLanguage(locale);
    const history = mapChatHistory([{
      role: "tool", type: "tool", name: "query", tool_call_id: "decision",
      content: {
        question: "Which next steps?", selection_mode: "multiple",
        options: [{ id: "a", label: "Revise", description: "Revise first" }, { id: "b", label: "Apply", description: "Apply now" }],
        selected_options: [{ id: "a", label: "Revise" }, { id: "b", label: "Apply" }],
        free_text: "Another decision", note: "Preserve this note",
      },
    }], createChatState());
    render(<MemoryRouter><ChatMessage message={history.state.messages[0]} /></MemoryRouter>);
    fireEvent.click(screen.getByRole("button"));
    const text = document.body.textContent;
    for (const part of ["Which next steps?", "Revise", "Apply", "Another decision", "Preserve this note"]) expect(text).toContain(part);
    expect(text).not.toContain("selected_options");
  });

  it.each(["firstChoice", "secondChoice", "thirdChoice", "other"])("keeps legacy %s records readable", async (choice) => {
    await i18n.changeLanguage("en-US");
    render(<ToolCallCard defaultExpanded entry={{
      name: "query", status: "success", toolCallId: "legacy",
      output: { question: "Old question", firstChoice: "First", secondChoice: "Second", thirdChoice: "Third", choice, note: "Old note" },
    }} />);
    expect(document.body.textContent).toContain("Old question");
    expect(document.body.textContent).toContain("Old note");
    if (choice !== "other") expect(document.body.textContent).toContain({ firstChoice: "First", secondChoice: "Second", thirdChoice: "Third" }[choice]);
  });
});

describe("analysis tool card", () => {
  it("shows a result link before expanding and renders current retry progress", async () => {
    await i18n.changeLanguage("zh-CN");
    render(<MemoryRouter><ToolCallCard entry={{
      name: "analyze_resume", toolCallId: "call", status: "running",
      analysis: { resourceType: "resume", resourceId: 3, status: "processing", progress: 0.5,
        message: "正在提取事实", modelError: "正在重试", error: null },
    }} /></MemoryRouter>);
    expect(screen.getByRole("link", { name: /查看分析详情/ }).getAttribute("href")).toBe("/resumes/3");
    expect(screen.queryByRole("progressbar")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /简历分析/ }));
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("50");
    expect(screen.getByText("正在重试")).toBeTruthy();
  });

  it("retains the failed JD link in English", async () => {
    await i18n.changeLanguage("en-US");
    const history = mapChatHistory([{
      role: "tool", type: "tool", name: "analyze_job_description", status: "error",
      content: { resource_type: "job_description", resource_id: 8, status: "failed", error: "Analysis was cancelled." },
    }], createChatState());
    render(<MemoryRouter><ChatMessage message={history.state.messages[0]} /></MemoryRouter>);
    expect(screen.getByRole("link", { name: /Open analysis details/ }).getAttribute("href")).toBe("/job-descriptions/8");
    expect(screen.getByText("Analysis was cancelled.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("resource_type");
  });
});

describe("web sources", () => {
  it.each(["find_similar", "find_similar_exa"])("shows clickable %s results in live chat and history", async (name) => {
    await i18n.changeLanguage("en-US");
    const url = "https://example.org/jobs/42";
    const output = [{ url, title: "Backend Engineer" }, { url: "javascript:alert(1)" }];
    const history = mapChatHistory([{
      role: "tool", type: "tool", name, tool_call_id: "history", content: output,
    }], createChatState());
    render(<MemoryRouter>
      <ToolCallCard defaultExpanded entry={{ name, toolCallId: "live", status: "success", output }} />
      <ChatMessage message={history.state.messages[0]} />
    </MemoryRouter>);
    fireEvent.click(screen.getAllByRole("button", { name: /Similar pages/ })[1]);
    expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([url, url]);
    expect(screen.getAllByText("Backend Engineer")).toHaveLength(2);
  });

  it("reports partial reads without counting failed URLs as successful", async () => {
    await i18n.changeLanguage("zh-CN");
    render(<ToolCallCard defaultExpanded entry={{
      name: "web_fetch", status: "success", toolCallId: "batch", output: [
        { url: "https://example.org/jobs/1", title: "工程师" },
        { url: "https://example.org/jobs/2", error: "fetch_failed", http_status: 403 },
        { url: "https://example.org/jobs/3", error: "no_content" },
      ],
    }} />);
    expect(screen.getByText("部分成功")).toBeTruthy();
    expect(screen.getByText("成功 1 个，失败 2 个")).toBeTruthy();
    expect(screen.getByText(/HTTP 403/)).toBeTruthy();
    expect(screen.getByText("未获取到网页正文")).toBeTruthy();
    expect(screen.getByRole("link", { name: /工程师/ })).toBeTruthy();
  });

  it("counts failures with non-clickable URLs and renders them as text", async () => {
    await i18n.changeLanguage("en-US");
    const valid = "https://example.org/jobs/1";
    const missing = "example.org/jobs/404";
    const unsafe = "javascript:alert(1)";
    render(<ToolCallCard defaultExpanded entry={{
      name: "web_fetch", status: "success", toolCallId: "batch", output: [
        { url: valid, title: "Engineer" },
        { url: missing, error: "fetch_failed", tag: "CRAWL_NOT_FOUND" },
        { url: unsafe, error: "no_content" },
      ],
    }} />);
    expect(screen.getByText("Partial success")).toBeTruthy();
    expect(screen.getByText("1 succeeded, 2 failed")).toBeTruthy();
    expect(screen.getByText(missing).closest("a")).toBeNull();
    expect(screen.getByText(unsafe).closest("a")).toBeNull();
    expect(screen.getByText(/CRAWL_NOT_FOUND/)).toBeTruthy();
    expect(screen.getByRole("link").getAttribute("href")).toBe(valid);
  });

  it.each([
    ["en-US", "未提取到可展示的搜索链接", "No displayable search links were found"],
    ["zh-CN", "No displayable search links were found", "未提取到可展示的搜索链接"],
  ])("uses the active %s locale for empty similar pages", async (locale, message, expected) => {
    await i18n.changeLanguage(locale);
    render(<ToolCallCard defaultExpanded entry={{
      name: "find_similar", status: "success", output: { message },
    }} />);
    expect(screen.getAllByText(expected)).toHaveLength(2);
    expect(screen.queryByText(message)).toBeNull();
  });

  it.each(["live", "history"])("shows per-URL errors in %s when every read failed", async (mode) => {
    await i18n.changeLanguage("en-US");
    const output = [{ url: "https://example.org/job", error: "fetch_failed", tag: "TIMEOUT" }];
    const labels = {
      toolError: "Tool failed", streamError: "Stream failed",
      incompleteStream: "Incomplete", agentInterrupted: "Interrupted",
    };
    const data = { tool_name: "web_fetch", tool_call_id: "read" };
    const started = reduceChatEvent(beginChat(createChatState(), "Read", undefined), {
      event: "tool_start", data,
    }, labels);
    const live = reduceChatEvent(started.state, {
      event: "tool_error", data: { ...data, output, detail: "Tool failed" },
    }, labels);
    const history = mapChatHistory([{
      role: "tool", type: "tool", name: "web_fetch", status: "error",
      tool_call_id: "read", content: output,
    }], createChatState());
    const messages = mode === "live" ? live.state.liveMessages : history.state.messages;
    const message = messages.find((item) => item.role === "tool");
    expect(message?.toolStatus).toBe("error");
    render(<MemoryRouter><ChatMessage message={message!} /></MemoryRouter>);
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByText("0 succeeded, 1 failed")).toBeTruthy();
    expect(screen.getByText(/Could not read this page · TIMEOUT/)).toBeTruthy();
  });
});
