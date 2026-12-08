// Watermelon Seeds: Tauri shell. The UI talks to the Python engine (engine/ws.py) through these commands.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde_json::Value;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use tauri::{AppHandle, Emitter};
use tauri_plugin_dialog::DialogExt;

const KEY_SERVICE: &str = "WatermelonSeeds";
const KEY_ACCOUNT: &str = "xai_api_key";

/// Folder holding ws.py and its .venv. Override with WS_ENGINE_DIR.
fn engine_dir() -> PathBuf {
    if let Ok(p) = std::env::var("WS_ENGINE_DIR") {
        return PathBuf::from(p);
    }
    PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/../../engine"))
}

fn engine_cmd(args: &[String]) -> Command {
    let dir = engine_dir();
    let mut cmd = Command::new(dir.join(".venv/bin/python"));
    cmd.arg(dir.join("ws.py")).args(args).current_dir(&dir);
    // Apps launched from the Dock get a minimal PATH; make Homebrew's ffmpeg visible.
    let path = std::env::var("PATH").unwrap_or_default();
    cmd.env("PATH", format!("/opt/homebrew/bin:/usr/local/bin:{path}"));
    cmd.env("PYTHONUNBUFFERED", "1");
    cmd
}

fn api_key() -> Option<String> {
    keyring::Entry::new(KEY_SERVICE, KEY_ACCOUNT).ok()?.get_password().ok()
}

/// Run a short engine command and return its JSON output.
#[tauri::command]
async fn engine(args: Vec<String>, input: Option<String>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        use std::io::Write;
        let mut child = engine_cmd(&args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("Could not start engine: {e}"))?;
        // Secrets (tokens, client secrets) go in on stdin so they never show in the process list.
        if let Some(mut stdin) = child.stdin.take() {
            let _ = stdin.write_all(input.unwrap_or_default().as_bytes());
        }
        let out = child.wait_with_output().map_err(|e| e.to_string())?;
        let text = String::from_utf8_lossy(&out.stdout);
        let last = text.lines().rev().find(|l| l.trim_start().starts_with(['{', '['])).unwrap_or("");
        let v: Value = serde_json::from_str(last).map_err(|_| {
            format!("Engine error: {}", String::from_utf8_lossy(&out.stderr).chars().rev().take(600).collect::<String>().chars().rev().collect::<String>())
        })?;
        if let Some(err) = v.get("error").and_then(|e| e.as_str()) {
            return Err(err.to_string());
        }
        Ok(v)
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Start a long engine job; each JSON line it prints is emitted as an "engine-event".
#[tauri::command]
fn start_job(app: AppHandle, args: Vec<String>) -> Result<(), String> {
    let mut cmd = engine_cmd(&args);
    if let Some(k) = api_key() {
        cmd.env("XAI_API_KEY", k);
    }
    let mut child = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Could not start engine: {e}"))?;
    let stdout = child.stdout.take().unwrap();
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if let Ok(v) = serde_json::from_str::<Value>(&line) {
                let _ = app.emit("engine-event", v);
            }
        }
        let status = child.wait();
        if !matches!(status, Ok(s) if s.success()) {
            let _ = app.emit("engine-exit", serde_json::json!({"ok": false}));
        } else {
            let _ = app.emit("engine-exit", serde_json::json!({"ok": true}));
        }
    });
    Ok(())
}

#[tauri::command]
fn set_api_key(key: String) -> Result<(), String> {
    let e = keyring::Entry::new(KEY_SERVICE, KEY_ACCOUNT).map_err(|e| e.to_string())?;
    if key.trim().is_empty() {
        let _ = e.delete_credential();
        return Ok(());
    }
    e.set_password(key.trim()).map_err(|e| e.to_string())
}

#[tauri::command]
fn has_api_key() -> bool {
    api_key().is_some()
}

#[tauri::command]
async fn pick_video(app: AppHandle) -> Option<String> {
    app.dialog()
        .file()
        .add_filter("Video", &["mp4", "mov", "m4v", "mkv", "webm"])
        .blocking_pick_file()
        .and_then(|f| f.into_path().ok())
        .map(|p| p.to_string_lossy().to_string())
}

#[tauri::command]
async fn pick_folder(app: AppHandle) -> Option<String> {
    app.dialog()
        .file()
        .blocking_pick_folder()
        .and_then(|f| f.into_path().ok())
        .map(|p| p.to_string_lossy().to_string())
}

/// Open a post's public page in the default browser (https links only).
#[tauri::command]
fn open_url(url: String) -> Result<(), String> {
    if !url.starts_with("https://") {
        return Err("Only https links can be opened.".into());
    }
    Command::new("open").arg(url).spawn().map(|_| ()).map_err(|e| e.to_string())
}

#[tauri::command]
fn reveal(path: String) -> Result<(), String> {
    Command::new("open").arg("-R").arg(path).spawn().map(|_| ()).map_err(|e| e.to_string())
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            engine, start_job, set_api_key, has_api_key, pick_video, pick_folder, reveal, open_url
        ])
        .run(tauri::generate_context!())
        .expect("error while running Watermelon Seeds");
}
