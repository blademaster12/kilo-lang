// Tenaxo for VS Code: starts tools/lsp/tenaxo_lsp.py (bundled in server/) over stdio.
// It only runs `tenaxo.py check`, `fmt` on a temporary copy, and reads the text: it never runs the program.
const path = require("path");
const fs = require("fs");
const vscode = require("vscode");
const { LanguageClient } = require("vscode-languageclient/node");

let client;

function compilerPath() {
  const conf = vscode.workspace.getConfiguration("tenaxo").get("compilerPath");
  if (conf) return conf;
  for (const f of vscode.workspace.workspaceFolders || []) {
    const p = path.join(f.uri.fsPath, "tenaxo.py");
    if (fs.existsSync(p)) return p;
  }
  return "";
}

function activate(context) {
  const conf = vscode.workspace.getConfiguration("tenaxo");
  if (!conf.get("languageServer")) return;
  const tenaxo = compilerPath();
  if (!tenaxo) {
    vscode.window.showWarningMessage("Tenaxo: tenaxo.py not found. Set tenaxo.compilerPath to get live errors (colours work without it).");
    return;
  }
  const python = conf.get("pythonPath") || "python3";
  const server = context.asAbsolutePath(path.join("server", "tenaxo_lsp.py"));
  const run = { command: python, args: [server], options: { env: { ...process.env, TENAXO: tenaxo } } };
  client = new LanguageClient("tenaxo", "Tenaxo", { run, debug: run }, { documentSelector: [{ language: "tenaxo" }] });
  client.start();
}

function deactivate() {
  return client ? client.stop() : undefined;
}

module.exports = { activate, deactivate };
