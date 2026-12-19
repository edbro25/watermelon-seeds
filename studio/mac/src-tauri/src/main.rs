// Watermelon Patch: full-screen shell for ../../index.html, plus Pip's connection to Claude.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use anthropic::types::beta::messages::{
    BetaEffortLevel, BetaFallbacksParam, BetaMessageParam, BetaOutputConfig, BetaStopReason, MessageCreateParams,
};
use anthropic::types::models::ModelListParams;
use anthropic::{ApiErrorKind, CallError, Client};
use schemars::JsonSchema;
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use std::io::Write;
use std::process::{Command, Stdio};

const MODEL: &str = "claude-opus-5-5";
const SERVICE: &str = "WatermelonSeeds";
const ACCOUNT: &str = "anthropic_api_key";

// What Pip may answer. Claude is held to these shapes.

#[derive(Serialize, Deserialize, JsonSchema)]
struct Short {
    short: String,
    reply: String,
    /// The company name only, when asked for.
    name: Option<String>,
}

#[derive(Serialize, Deserialize, JsonSchema)]
struct Pillar {
    name: String,
    line: String,
}

#[derive(Serialize, Deserialize, JsonSchema)]
struct Seed {
    channel: String,
    title: String,
    copy: String,
}

#[derive(Serialize, Deserialize, JsonSchema)]
struct Plan {
    idea: String,
    why: String,
    pillars: Vec<Pillar>,
    seeds: Vec<Seed>,
    reply: String,
}

#[derive(Serialize, Deserialize, JsonSchema)]
struct Posts {
    channel: String,
    posts: u32,
}

#[derive(Serialize, Deserialize, JsonSchema)]
struct Tweak {
    reply: String,
    add: Option<Vec<String>>,
    remove: Option<Vec<String>>,
    idea: Option<String>,
    why: Option<String>,
    pillars: Option<Vec<Pillar>>,
    audience: Option<String>,
    #[serde(rename = "perWeek")]
    per_week: Option<Vec<Posts>>,
}

#[derive(Serialize, Deserialize, JsonSchema)]
struct Point {
    title: String,
    detail: String,
}

#[derive(Serialize, Deserialize, JsonSchema)]
struct Share {
    channel: String,
    percent: f64,
}

/// One Grower's piece of work, handed to the next.
#[derive(Serialize, Deserialize, JsonSchema)]
struct Work {
    headline: String,
    points: Vec<Point>,
    handoff: String,
    decision: Option<String>,
    split: Option<Vec<Share>>,
}

// The key lives in the Mac's Keychain. Going through /usr/bin/security keeps rebuilt copies of
// the app from triggering a Keychain prompt; the key is sent on stdin so it never shows in the
// process list.

fn read_key() -> Option<String> {
    let out = Command::new("/usr/bin/security")
        .args(["find-generic-password", "-s", SERVICE, "-a", ACCOUNT, "-w"])
        .output()
        .ok()?;
    let key = String::from_utf8(out.stdout).ok()?.trim().to_string();
    (out.status.success() && !key.is_empty()).then_some(key)
}

fn store_key(key: &str) -> Result<(), String> {
    let fail = || "The Mac's Keychain didn't save the key.".to_string();
    let mut child = Command::new("/usr/bin/security")
        .arg("-i")
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| fail())?;
    if let Some(mut stdin) = child.stdin.take() {
        writeln!(stdin, "add-generic-password -U -s {SERVICE} -a {ACCOUNT} -w {key}").map_err(|_| fail())?;
    }
    child.wait().map_err(|_| fail())?;
    if read_key().as_deref() == Some(key) { Ok(()) } else { Err(fail()) }
}

fn explain(e: CallError) -> String {
    match e {
        CallError::Api(e) => match e.kind() {
            ApiErrorKind::Authentication => "Claude didn't accept that key. Check it and connect again.".into(),
            ApiErrorKind::PermissionDenied => "That key isn't allowed to use this Claude model.".into(),
            ApiErrorKind::RateLimit => "Claude is busy or your limit is reached. Try again in a minute.".into(),
            ApiErrorKind::PaymentRequired => "Your Claude account is out of credit.".into(),
            _ => format!("Claude couldn't answer: {e}"),
        },
        CallError::Timeout(_) => "Claude took too long to answer. Try again.".into(),
        CallError::Connection(_) => "I can't reach Claude. Check your internet connection.".into(),
        _ => "Something went wrong talking to Claude. Try again.".into(),
    }
}

fn client_for(key: &str) -> Result<Client, String> {
    Client::new(key).map_err(|_| "That key can't be used. Connect Pip again.".to_string())
}

async fn ask<T: JsonSchema + DeserializeOwned + Serialize>(
    client: &Client,
    system: String,
    prompt: String,
    effort: BetaEffortLevel,
) -> Result<serde_json::Value, String> {
    let params = MessageCreateParams::new(MODEL, [BetaMessageParam::user(prompt)], 16000)
        .system(system)
        .output_config(BetaOutputConfig::new().effort(effort))
        .add_beta("server-side-fallback-2026-07-01")
        .fallbacks(BetaFallbacksParam::Default);
    let reply = client.beta().messages().parse::<T>(params).await.map_err(explain)?;
    if reply.message.stop_reason == Some(BetaStopReason::Refusal) {
        return Err("Claude declined that one. Try wording it differently.".into());
    }
    let out = reply.parsed_output.map_err(|_| "Claude's answer came back incomplete. Try again.".to_string())?;
    serde_json::to_value(out).map_err(|e| e.to_string())
}

#[tauri::command(async)]
fn has_key() -> bool {
    read_key().is_some()
}

/// Check the key with a free request, then save it.
#[tauri::command]
async fn connect(key: String) -> Result<(), String> {
    let key = key.trim().to_string();
    if key.is_empty() || !key.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
        return Err("That doesn't look like a Claude API key. It starts with sk-ant.".into());
    }
    client_for(&key)?.models().list(ModelListParams::new()).await.map_err(explain)?;
    store_key(&key)
}

#[tauri::command(async)]
fn disconnect() -> Result<(), String> {
    let _ = Command::new("/usr/bin/security")
        .args(["delete-generic-password", "-s", SERVICE, "-a", ACCOUNT])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    if read_key().is_none() { Ok(()) } else { Err("The Keychain didn't remove the key.".into()) }
}

#[tauri::command]
async fn think(kind: String, system: String, prompt: String) -> Result<serde_json::Value, String> {
    let key = read_key().ok_or("Pip isn't connected to Claude yet.")?;
    let client = client_for(&key)?;
    match kind.as_str() {
        "short" => ask::<Short>(&client, system, prompt, BetaEffortLevel::Low).await,
        "plan" => ask::<Plan>(&client, system, prompt, BetaEffortLevel::High).await,
        "tweak" => ask::<Tweak>(&client, system, prompt, BetaEffortLevel::Medium).await,
        "crew" => ask::<Work>(&client, system, prompt, BetaEffortLevel::Medium).await,
        _ => Err("Unknown request.".into()),
    }
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![has_key, connect, disconnect, think])
        .run(tauri::generate_context!())
        .expect("error while running Watermelon Patch");
}

#[cfg(test)]
mod tests {
    use super::*;
    use anthropic::transport::mock::MockHttpClient;
    use anthropic::types::messages::Message;

    #[tokio::test]
    async fn plan_request_and_reply() {
        let api = MockHttpClient::new();
        api.push_message(Message::mock(
            r#"{"idea":"a","why":"b","pillars":[{"name":"n","line":"l"}],"seeds":[],"reply":"hi"}"#,
        ));
        let v = ask::<Plan>(&api.client(), "sys".into(), "hello".into(), BetaEffortLevel::High).await.unwrap();
        assert_eq!(v["idea"], "a");
        println!("{:#?}", api.requests());
    }

    #[tokio::test]
    async fn grower_request_and_reply() {
        let api = MockHttpClient::new();
        api.push_message(Message::mock(
            r#"{"headline":"h","points":[{"title":"t","detail":"d"}],"handoff":"x","split":[{"channel":"tiktok","percent":60}]}"#,
        ));
        let v = ask::<Work>(&api.client(), "sys".into(), "hello".into(), BetaEffortLevel::Medium).await.unwrap();
        assert_eq!(v["split"][0]["percent"], 60.0);
        assert!(v["decision"].is_null());
    }

    /// Talks to Anthropic with a made-up key, so it costs nothing.
    #[tokio::test]
    async fn bad_key_is_refused_and_not_saved() {
        let before = read_key().is_some();
        let e = connect("sk-ant-not-a-real-key".into()).await.unwrap_err();
        assert!(e.contains("didn't accept"), "{e}");
        assert_eq!(before, read_key().is_some());
    }
}
