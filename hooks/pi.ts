/** Saves the session each time Pi stops. */
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const RECALL = join(homedir(), ".local/bin/recall");

export default function recallExtension(pi: ExtensionAPI): void {
	pi.on("agent_settled", async (_event, ctx) => {
		const log = ctx.sessionManager.getSessionFile();
		if (!log) return;
		const save = await pi.exec(RECALL, ["save", "--later", log]);

		if (save.code !== 0) ctx.ui.notify(`recall: ${save.stderr.trim() || `exit code ${save.code}`}`, "warning");
	});
}
