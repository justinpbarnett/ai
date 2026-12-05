import { createHash } from "node:crypto";
import type { AssistantMessage, AssistantMessageEvent } from "@earendil-works/pi-ai";
import type { ExtensionContext } from "@earendil-works/pi-coding-agent";
import { plain, safeLabel } from "./screening.js";

export const THINKING_ENTRY = "tool-explainer.thinking.v2";
const COLLAPSED_MARK = "▸";
const EXPANDED_MARK = "▾";
const MAX_THOUGHT_TAIL = 600;

export type ThinkingRun = { startIndex: number; text: string; complete: boolean };
export type ThoughtMetrics = { durationMs?: number; tokens: number };
export type SavedThought = { key: string; durationMs?: number; tokens: number };
type Branch = ReturnType<ExtensionContext["sessionManager"]["getBranch"]>;

export type ThinkingHost = {
	enabled(): boolean;
	expanded(): boolean;
	save(record: SavedThought): void;
	now?(): number;
};

type LiveState = {
	startedAt: Map<number, number>;
	durations: Map<number, number>;
	activeSpan?: number;
	activeText?: string;
};

export function thoughtTail(message: AssistantMessage | undefined): string | undefined {
	const run = message && thinkingRuns(message).at(-1)?.text;
	if (!run || /```|~~~/.test(run)) return;
	const tail = plain(run).replace(/\s+/gu, " ").trim().slice(-MAX_THOUGHT_TAIL);
	if (tail && safeLabel(tail)) return tail;
}

export function thinkingRuns(message: AssistantMessage): ThinkingRun[] {
	const runs: ThinkingRun[] = [];
	const { content } = message;
	for (let i = 0; i < content.length; i++) {
		if (content[i]!.type !== "thinking") continue;
		const startIndex = i;
		const parts: string[] = [];
		for (; i < content.length; i++) {
			const block = content[i]!;
			if (block.type !== "thinking") break;
			const text = block.thinking.trim();
			if (text) parts.push(text);
		}
		const complete = i < content.length;
		i--;
		if (parts.length) runs.push({ startIndex, text: parts.join("\n\n"), complete });
	}
	return runs;
}

function thinkingSpanStart(content: AssistantMessage["content"], index: number): number {
	let start = Math.min(index, content.length - 1);
	while (start > 0 && content[start - 1]?.type === "thinking") start--;
	return Math.max(0, start);
}

function keyOf(text: string): string {
	return createHash("sha1").update(text).digest("hex");
}

export function estimateThoughtTokens(text: string): number {
	return Math.max(1, Math.ceil(text.length / 4));
}

export function allocateReasoningTokens(runs: readonly ThinkingRun[], reasoningTokens: number | undefined): number[] {
	const total = typeof reasoningTokens === "number" && Number.isFinite(reasoningTokens) ? Math.round(reasoningTokens) : 0;
	if (total <= 0 || total < runs.length) return runs.map((run) => estimateThoughtTokens(run.text));
	if (runs.length === 1) return [total];
	const lengths = runs.map((run) => Math.max(1, run.text.length));
	const sum = lengths.reduce((acc, value) => acc + value, 0);
	const exact = lengths.map((length) => (length / sum) * total);
	const allocated = exact.map((value) => Math.max(1, Math.floor(value)));
	let diff = total - allocated.reduce((acc, value) => acc + value, 0);
	const order = exact.map((value, index) => ({ index, remainder: value - Math.floor(value) }));
	if (diff > 0) {
		order.sort((a, b) => b.remainder - a.remainder);
		for (let i = 0; i < diff; i++) allocated[order[i % order.length]!.index]! += 1;
	} else if (diff < 0) {
		order.sort((a, b) => a.remainder - b.remainder);
		for (const item of order) {
			if (diff === 0) break;
			if (allocated[item.index]! > 1) {
				allocated[item.index]! -= 1;
				diff += 1;
			}
		}
	}
	return allocated;
}

export function formatDuration(ms: number): string {
	const clamped = Math.max(0, ms);
	if (clamped < 1000) return "<1s";
	const totalSeconds = Math.round(clamped / 1000);
	if (totalSeconds < 60) return `${totalSeconds}s`;
	const minutes = Math.floor(totalSeconds / 60);
	const seconds = totalSeconds % 60;
	return seconds ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

export function formatTokens(tokens: number): string {
	const count = Math.max(1, Math.round(tokens));
	return `${count.toLocaleString("en-US")} ${count === 1 ? "token" : "tokens"}`;
}

export function formatThoughtHeader(
	expanded: boolean,
	state: { streaming: boolean; durationMs?: number; tokens: number },
): string {
	const mark = expanded ? EXPANDED_MARK : COLLAPSED_MARK;
	const tokens = formatTokens(state.tokens);
	if (state.streaming) {
		return state.durationMs !== undefined
			? `${mark} Thinking… ${formatDuration(state.durationMs)}, ${tokens}`
			: `${mark} Thinking… ${tokens}`;
	}
	return state.durationMs !== undefined
		? `${mark} Thought for ${formatDuration(state.durationMs)}, ${tokens}`
		: `${mark} Thought, ${tokens}`;
}

function readThought(data: unknown): SavedThought | undefined {
	if (!data || typeof data !== "object") return;
	const { key, durationMs, tokens } = data as Partial<SavedThought>;
	if (typeof key !== "string" || !/^[0-9a-f]{40}$/.test(key)) return;
	if (typeof tokens !== "number" || !Number.isFinite(tokens) || tokens <= 0) return;
	if (durationMs !== undefined && (typeof durationMs !== "number" || !Number.isFinite(durationMs) || durationMs < 0)) return;
	return durationMs !== undefined ? { key, durationMs, tokens } : { key, tokens };
}

export class ThinkingBlocks {
	private readonly metrics = new Map<string, ThoughtMetrics>();
	private live?: LiveState;

	constructor(private readonly host: ThinkingHost) {}

	private now(): number {
		return this.host.now ? this.host.now() : Date.now();
	}

	reset() {
		this.live = undefined;
	}

	restore(branch: Branch) {
		for (const entry of branch) {
			if (entry.type !== "custom" || entry.customType !== THINKING_ENTRY) continue;
			const record = readThought(entry.data);
			if (record) this.metrics.set(record.key, { durationMs: record.durationMs, tokens: record.tokens });
		}
	}

	observeStart() {
		this.live = { startedAt: new Map(), durations: new Map() };
	}

	observeUpdate(message: AssistantMessage, event: AssistantMessageEvent) {
		const live: LiveState = this.live ??= { startedAt: new Map(), durations: new Map() };
		switch (event.type) {
			case "thinking_start":
			case "thinking_delta": {
				const span = thinkingSpanStart(message.content, event.contentIndex);
				if (!live.startedAt.has(span)) live.startedAt.set(span, this.now());
				live.durations.delete(span);
				live.activeSpan = span;
				live.activeText = thinkingRuns(message).find((run) => run.startIndex === span)?.text;
				return;
			}
			case "thinking_end": {
				const span = thinkingSpanStart(message.content, event.contentIndex);
				this.finalizeSpan(message, live, span);
				if (live.activeSpan === span) {
					live.activeSpan = undefined;
					live.activeText = undefined;
				}
				return;
			}
			case "text_start":
			case "toolcall_start": {
				if (live.activeSpan !== undefined) {
					this.finalizeSpan(message, live, live.activeSpan);
					live.activeSpan = undefined;
					live.activeText = undefined;
				}
				return;
			}
		}
	}

	observeEnd(message: AssistantMessage) {
		const live = this.live;
		const runs = thinkingRuns(message);
		if (runs.length) {
			const endTime = this.now();
			const tokensByRun = allocateReasoningTokens(runs, message.usage?.reasoning);
			runs.forEach((run, index) => {
				const key = keyOf(run.text);
				const startedAt = live?.startedAt.get(run.startIndex);
				const durationMs = live?.durations.get(run.startIndex)
					?? (startedAt !== undefined ? Math.max(0, endTime - startedAt) : undefined);
				const tokens = tokensByRun[index]!;
				this.metrics.set(key, { durationMs, tokens });
				this.host.save(durationMs !== undefined ? { key, durationMs, tokens } : { key, tokens });
			});
		}
		this.live = undefined;
	}

	private finalizeSpan(message: AssistantMessage, live: LiveState, span: number) {
		const startedAt = live.startedAt.get(span);
		const durationMs = live.durations.get(span)
			?? (startedAt !== undefined ? Math.max(0, this.now() - startedAt) : undefined);
		if (durationMs !== undefined) live.durations.set(span, durationMs);
		const run = thinkingRuns(message).find((item) => item.startIndex === span);
		if (!run) return;
		this.metrics.set(keyOf(run.text), { durationMs, tokens: estimateThoughtTokens(run.text) });
	}

	readonly transform = (markdown: string, { isStreaming }: { isStreaming: boolean }): string => {
		if (!this.host.enabled()) return markdown;
		const expanded = this.host.expanded();
		const activeSpan = this.live?.activeSpan;
		const isActivelyStreaming = isStreaming && activeSpan !== undefined && markdown === this.live?.activeText;
		let header: string;
		if (isActivelyStreaming) {
			const startedAt = this.live?.startedAt.get(activeSpan);
			const durationMs = startedAt !== undefined ? Math.max(0, this.now() - startedAt) : undefined;
			header = formatThoughtHeader(expanded, { streaming: true, durationMs, tokens: estimateThoughtTokens(markdown) });
		} else {
			const recorded = this.metrics.get(keyOf(markdown));
			if (recorded) {
				header = formatThoughtHeader(expanded, { streaming: false, durationMs: recorded.durationMs, tokens: recorded.tokens });
			} else if (isStreaming) {
				const startedAt = activeSpan !== undefined ? this.live?.startedAt.get(activeSpan) : undefined;
				const durationMs = startedAt !== undefined ? Math.max(0, this.now() - startedAt) : undefined;
				header = formatThoughtHeader(expanded, { streaming: true, durationMs, tokens: estimateThoughtTokens(markdown) });
			} else {
				header = formatThoughtHeader(expanded, { streaming: false, tokens: estimateThoughtTokens(markdown) });
			}
		}
		return expanded ? `${header}\n\n${markdown}` : header;
	};
}
