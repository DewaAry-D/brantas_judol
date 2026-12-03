/**
 * Opsi A (Non-Docker): Konfigurasi PM2 Auto-Restart 24 Jam untuk 4 Laptop.
 *
 * Cara pakai sesuai peran laptop (pastikan .venv & .env sudah siap):
 * - Laptop 1: pm2 start ecosystem.config.js --only certstream,dork,judge,dashboard
 * - Laptop 2: pm2 start ecosystem.config.js --only dork,judge,snowball,dashboard
 * - Laptop 3: pm2 start ecosystem.config.js --only dork,judge,snowball,dashboard
 * - Laptop 4: pm2 start ecosystem.config.js --only dork,judge,dashboard
 */

const fs = require("fs");
const path = require("path");

const logsDir = path.join(__dirname, "logs");
if (!fs.existsSync(logsDir)) {
  fs.mkdirSync(logsDir, { recursive: true });
}

function resolvePython() {
  const candidates = [
    path.join(__dirname, ".venv", "Scripts", "pythonw.exe"),
    path.join(__dirname, ".venv", "Scripts", "python.exe"),
    path.join(__dirname, ".venv", "bin", "python"),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return process.platform === "win32" ? "pythonw" : "python3";
}

const pythonBin = resolvePython();

function makeApp(name, moduleName) {
  return {
    name,
    script: pythonBin,
    interpreter: "none",
    args: `-m ${moduleName}`,
    cwd: __dirname,
    windowsHide: true,
    autorestart: true,
    exp_backoff_restart_delay: 2000,
    max_memory_restart: "450M",
    watch: false,
    merge_logs: true,
    time: true,
    out_file: path.join(logsDir, `${name}-out.log`),
    error_file: path.join(logsDir, `${name}-err.log`),
    env: {
      PYTHONUNBUFFERED: "1",
    },
  };
}

module.exports = {
  apps: [
    makeApp("certstream", "src.workers.certstream"),
    makeApp("dork", "src.workers.dorker"),
    makeApp("snowball", "src.workers.snowball"),
    makeApp("judge", "src.workers.judge"),
    makeApp("dashboard", "src.dashboard.app"),
  ],
};
