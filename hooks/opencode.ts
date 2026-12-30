/** Saves the session each time an agent of it stops. */
import { execFile } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import type { Plugin } from "@opencode/plugin";

const RECALL = join(homedir(), ".local/bin/recall");
const DATA = process.env.XDG_DATA_HOME || join(homedir(), ".local/share");
const SESSIONS = join(DATA, "opencode/opencode.db");
const run = promisify(execFile);

/** Each open folder has its own copy of the plugin, and each copy gets the events of all folders. */
async function save(ctx: Plugin.Context, sessionID: string): Promise<void> {
	const session = await ctx.session.get({ sessionID });

	if (session.location.directory !== ctx.location.directory) return;
	await run(RECALL, ["save", "--later", join(SESSIONS, sessionID)]);
}

const recallPlugin: Plugin.Plugin = {
	id: "vzlentin.recall",
	setup(ctx) {
		const unload = new AbortController();
		const stops = ctx.event.subscribe({
			types: ["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"],
			signal: unload.signal,
		});

		void (async () => {
			for await (const { data } of stops) {
				save(ctx, data.sessionID).catch((error) => console.error(`recall: ${error.stderr?.trim() || error.message}`));
			}
		})();
		return () => unload.abort();
	},
};

export default recallPlugin;
