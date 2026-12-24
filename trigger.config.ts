import { defineConfig } from "@trigger.dev/sdk";
import { pythonExtension } from "@trigger.dev/python/extension";
import { additionalFiles } from "@trigger.dev/build/extensions/core";

export default defineConfig({
  project: "proj_rnpmddmlwlriqfkdyieo", // from the Trigger.dev dashboard
  maxDuration: 1200,
  build: {
    extensions: [
      pythonExtension({ scripts: ["./run.py", "./listening/**/*.py"], requirementsFile: "./requirements.txt", devPythonBinaryPath: ".venv/bin/python" }),
      additionalFiles({ files: ["./brands/**", "./listening/schema.sql"] }),
    ],
  },
});
