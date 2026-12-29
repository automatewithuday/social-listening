import { schedules } from "@trigger.dev/sdk";
import { python } from "@trigger.dev/python";

// One tick every 10 minutes, same as the launchd plist. Env vars (TREG_API_KEY, SLACK_WEBHOOK_URL, ANTHROPIC_API_KEY,
// TYPESAFE_API_KEY, TZ, and the database URL) are set in the Trigger.dev dashboard and passed through to Python.
export const tick = schedules.task({
  id: "listening-tick",
  cron: { pattern: "*/10 * * * *", timezone: "Asia/Kolkata", window: "0m" },
  run: async () => {
    // LISTENING_BRAND picks brands/<name>.toml; unset, Python takes the first brand file in the build.
    const brand = process.env.LISTENING_BRAND;
    const r = await python.runScript("./run.py", [...(brand ? ["--brand", brand] : []), "tick"], { env: process.env as Record<string, string> });
    console.log(r.stdout);
    if (r.stderr) console.error(r.stderr);
    if (r.exitCode !== 0) throw new Error(`tick exited ${r.exitCode}: ${r.stderr.slice(-1500)}`); // a Python crash must show as a failed run
    return { tail: r.stdout.slice(-2000) };
  },
});
