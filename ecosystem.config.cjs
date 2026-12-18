const path = require("node:path");

module.exports = {
  apps: [{
    name: "modern-gtmurmur",
    cwd: __dirname,
    script: path.join(__dirname, "modern_gtmurmur.py"),
    interpreter: process.env.GTMURMUR_PYTHON || path.join(
      __dirname, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python"
    ),
    interpreter_args: "-u",
    args: ["--config", path.join(__dirname, "query.config.json")],
    autorestart: true,
    restart_delay: 5000,
    min_uptime: "10s",
    max_restarts: 10,
    max_memory_restart: "128M",
    windowsHide: true,
  }],
};
