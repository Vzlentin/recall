/** Saves the session each time an agent of it stops. */
import { execFile } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";
import { contribute, defineFacet, reportError } from "@earendil-works/pi-roam/v1";
import { defineExtension, GenerationTask, hook, WorkerRuntime } from "@earendil-works/pi-roam/v1/worker";
import { HarnessPlugins } from "@earendil-works/pi-roam/v1/worker/harness";
import { recallPlugin } from "./plugin.ts";

const RECALL = join(homedir(), ".local/bin/recall");

export default defineFacet((host) => {
	contribute(host, recallPlugin.id("save"), (part) => {
		const runtime = part.registry(WorkerRuntime);

		part.contribute(HarnessPlugins, [
			defineExtension({
				name: recallPlugin.id("save"),
				hooks: [
					hook(GenerationTask, {
						onRunEnd: (_end, _api, context) => {
							const log = join(runtime.value.dir, "store.sqlite");

							execFile(RECALL, ["save", "--later", log], (error, _stdout, stderr) => {
								if (error) reportError("recall", new Error(stderr.trim() || error.message), context);
							});
						},
					}),
				],
			}),
		]);
	});
});
