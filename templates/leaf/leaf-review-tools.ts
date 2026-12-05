/**
 * leaf-review-tools: Leaf's `leaf_review_plan` and `leaf_review_changes` tools
 * for Pi, offered only where a person can answer them.
 *
 * Adapted from integrations/pi/leaf-margin.ts in Leaf
 * (https://github.com/DeepanshuMishraa/leaf), under its MIT License:
 *
 *   MIT License
 *
 *   Copyright (c) 2026 Deepanshu Mishra
 *
 *   Permission is hereby granted, free of charge, to any person obtaining a copy
 *   of this software and associated documentation files (the "Software"), to deal
 *   in the Software without restriction, including without limitation the rights
 *   to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 *   copies of the Software, and to permit persons to whom the Software is
 *   furnished to do so, subject to the following conditions:
 *
 *   The above copyright notice and this permission notice shall be included in all
 *   copies or substantial portions of the Software.
 *
 *   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 *   IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 *   FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 *   AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 *   LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 *   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 *   SOFTWARE.
 *
 * Installed by `./dot leaf pi --apply` from templates/leaf/ in the dotfiles
 * repo; edit it there (see docs/leaf.md).
 *
 * Both tools run `leaf plan|review ... --wait`, which blocks until the person
 * sends a review. So they are registered per session, in session_start, only in
 * the interactive TUI inside Rex, tmux or Herdr. In print, json or rpc mode
 * (scripted runs, subagents) nobody can answer and a call would hang. A
 * subagent started from a Rex pane inherits REX_BLOCK, so the mode is what
 * keeps it out. Tool names, labels, descriptions and parameters match upstream
 * so Leaf's skills still describe them.
 */

import { homedir } from "node:os";
import { join } from "node:path";
import { Type } from "@earendil-works/pi-ai";
import { defineTool, type ExtensionAPI } from "@earendil-works/pi-coding-agent";

export const TOOL_NAMES = ["leaf_review_plan", "leaf_review_changes"] as const;

/** Whether this session should get the review tools. */
export function reviewToolsWanted(mode: string | undefined, env: Record<string, string | undefined>): boolean {
	if (mode !== "tui") return false;
	return Boolean(env.REX_BLOCK) || Boolean(env.TMUX) || env.HERDR_ENV === "1";
}

/** The pinned install from `./dot leaf --apply`, resolved when a tool runs. */
export const leafPath = () => join(homedir(), ".local", "bin", "leaf");

/** Runs leaf until the person sends the review, and hands it to the model. */
async function review(pi: ExtensionAPI, args: string[], signal?: AbortSignal) {
	const result = await pi.exec(leafPath(), [...args, "--wait"], { signal });
	const text = (result.stdout || result.stderr || "").trim();
	return {
		content: [{ type: "text" as const, text: text || "leaf returned no review." }],
		details: { code: result.code },
		isError: result.code !== 0,
	};
}

const submitPlan = (pi: ExtensionAPI) =>
	defineTool({
		name: "leaf_review_plan",
		label: "Review plan in leaf",
		description:
			"Show a Markdown plan file to the person for review in leaf, and wait for their verdict. " +
			"Write the plan to a file first. The result is their review: approved, approved with notes, " +
			"or changes requested with numbered items to address. Don't start implementing a plan " +
			"until it's approved.",
		parameters: Type.Object({
			path: Type.String({ description: "Path to the Markdown plan file" }),
		}),
		async execute(_id, params, signal) {
			return review(pi, ["plan", params.path], signal);
		},
	});

export const splitArgs = (text: string): string[] => {
	const out: string[] = [];
	let current = "";
	let quote: '"' | "'" | null = null;
	for (const ch of text) {
		if (quote) {
			if (ch === quote) quote = null;
			else current += ch;
		} else if ((ch === '"' || ch === "'") && current === "") {
			// Quotes open only at a token's start, so an apostrophe inside a
			// word (it's-a.patch, /Users/o'neil) stays literal.
			quote = ch;
		} else if (/\s/.test(ch)) {
			if (current) {
				out.push(current);
				current = "";
			}
		} else {
			current += ch;
		}
	}
	if (current) out.push(current);
	return out;
};

const requestReview = (pi: ExtensionAPI) =>
	defineTool({
		name: "leaf_review_changes",
		label: "Review changes in leaf",
		description:
			"Show your code changes to the person for review in leaf, file by file, and wait for their " +
			"verdict. The result is their review: approved, approved with notes, or changes requested " +
			"with numbered items grouped by file.",
		parameters: Type.Object({
			source: Type.Optional(
				Type.String({
					description:
						"What to review: empty for unstaged changes, or --staged, --branch, a range such as main...HEAD, or a pull request link",
				}),
			),
		}),
		async execute(_id, params, signal) {
			const source = splitArgs(params.source ?? "");
			return review(pi, ["review", ...source], signal);
		},
	});

export default function (pi: ExtensionAPI) {
	// Pi builds a new extension instance for /new, /resume, /fork and /reload,
	// so this flag is per instance; the tool check below covers tools that
	// outlive one (or another copy of them, such as Leaf's own leaf-margin.ts).
	let registered = false;
	pi.on("session_start", (_event, ctx) => {
		if (registered || !reviewToolsWanted(ctx.mode, process.env)) return;
		const present = new Set(pi.getAllTools().map((tool) => tool.name));
		if (TOOL_NAMES.some((name) => present.has(name))) return;
		pi.registerTool(submitPlan(pi));
		pi.registerTool(requestReview(pi));
		registered = true;
	});
}
