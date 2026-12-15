// Test-only child of the upstream chat-completions module, compiled in a scratch tree.
use super::{
    ChatCompletionRequest, ValidatedJson, prepare_chat_request, validate_tool_declarations,
};
use crate::error::ApiError;
use crate::lora::LoraModelResolution;
use crate::model_names::ServedModelNames;
use crate::utils::ResolvedRequestContext;
use axum::extract::FromRequest;
use serde_json::{Value, json};
use std::io::BufRead;
use std::sync::Arc;
use vllm_chat::{ChatRenderer, KimiK3ChatRenderer, KimiK3Variant};
use vllm_engine_core_client::protocol::structured_outputs::StructuredOutputBackend;
use vllm_text::{SamplingHints, SamplingLimits, lower_sampling_params};
use vllm_tokenizer::test_utils::TestTokenizer;

const OPEN: u32 = 256;
const CLOSE: u32 = 257;
const SEP: u32 = 258;

fn tag(name: &str) -> Vec<u32> {
    [OPEN]
        .into_iter()
        .chain(name.bytes().map(u32::from))
        .chain([SEP])
        .collect()
}

// Ordinary text is encoded as bytes by TestTokenizer. Control ids cannot be
// forged by a user spelling a tag or an effort instruction in a message.
fn read_prompt(ids: &[u32]) -> Option<(&'static str, Option<&'static str>, usize)> {
    let think = tag("think");
    let channel = if ids.ends_with(&think) {
        "think"
    } else if ids.ends_with(&tag("response")) {
        "response"
    } else {
        return None;
    };
    let header = tag(r#"message role="system" type="thinking-effort""#);
    let mut effort = None;
    for (offset, _) in ids
        .windows(header.len())
        .enumerate()
        .filter(|(_, w)| *w == header)
    {
        let tail = &ids[offset + header.len()..];
        let end = tail.iter().position(|v| *v == CLOSE)?;
        let body: Vec<u8> = tail[..end]
            .iter()
            .copied()
            .map(u8::try_from)
            .collect::<Result<_, _>>()
            .ok()?;
        let setting = std::str::from_utf8(&body)
            .ok()?
            .rsplit_once("thinking_effort=")?
            .1;
        let grade = ["low", "medium", "high", "max"]
            .into_iter()
            .find(|v| setting.strip_prefix(v) == Some("`."))?;
        if effort.replace(grade).is_some() {
            return None;
        }
    }
    // A history message may still have empty structural think tags after a keep filter.
    let history = ids
        .windows(think.len() + 1)
        .filter(|w| w.starts_with(&think) && w[think.len()] != CLOSE)
        .count();
    Some((channel, effort, history))
}

fn rejected(stage: &str, error: ApiError) -> Value {
    let status = error.status_code().as_u16();
    // Axum names the serde field in its diagnostic, even when error.param is null.
    // Never export the diagnostic text, which can include values from the prompt.
    let field = match &error {
        ApiError::JsonParseError { message } => message
            .strip_prefix("Failed to deserialize the JSON body into the target type: ")
            .and_then(|s| s.split_once(": "))
            .map(|(path, _)| path)
            .filter(|path| matches!(*path, "thinking.effort" | "thinking.type" | "thinking.keep")),
        _ => None,
    };
    let param = match &error {
        ApiError::InvalidRequest { param, .. } => *param,
        _ => None,
    };
    json!({"stage": stage, "status": status, "param": param, "error_field": field})
}

async fn inspect(body: &Value) -> Result<Value, Value> {
    let http = axum::http::Request::builder()
        .uri("/v1/chat/completions")
        .method("POST")
        .header("content-type", "application/json")
        .body(axum::body::Body::from(body.to_string()))
        .unwrap();
    let ValidatedJson(request) = ValidatedJson::<ChatCompletionRequest>::from_request(http, &())
        .await
        .map_err(|e| rejected("deserialize", e))?;
    let model = request
        .model
        .as_deref()
        .filter(|s| !s.is_empty())
        .ok_or(json!({"stage":"model"}))?;
    let served = LoraModelResolution {
        model_names: ServedModelNames::new(vec![model.to_owned()]),
        lora_request: None,
    };
    validate_tool_declarations(request.tools.as_deref(), &request.messages, Some("kimi_k3"))
        .map_err(|e| rejected("tools", e))?;
    let prepared = prepare_chat_request(request, &served, ResolvedRequestContext::default())
        .map_err(|e| rejected("prepare", e))?;
    let n = prepared.n.get();
    let chat = prepared.chat_request;
    let kwargs = &chat.chat_options.template_kwargs;
    let keep = match kwargs.get("keep") {
        None => json!({"present":false}),
        Some(v) => json!({"present":true,"value":v}),
    };
    let tokenizer = Arc::new(
        TestTokenizer::new()
            .with_special_token("<|open|>", OPEN)
            .with_special_token("<|close|>", CLOSE)
            .with_special_token("<|sep|>", SEP)
            .with_special_token("<|end_of_msg|>", 259)
            .with_special_token("<|media_pad|>", 260),
    );
    let renderer = KimiK3ChatRenderer::new(
        tokenizer.clone(),
        Default::default(),
        KimiK3Variant::from_model_type("kimi_k31"),
    );
    let rendered = renderer
        .render(&chat)
        .map_err(|_| json!({"stage":"render"}))?;
    let ids = rendered
        .prompt
        .into_token_ids()
        .map_err(|_| json!({"stage":"tokens"}))?;
    let (channel, effort, history) = read_prompt(&ids).ok_or(json!({"stage":"markers"}))?;
    let sampling = lower_sampling_params(
        chat.sampling_params,
        SamplingHints::default(),
        SamplingLimits {
            max_model_len: 1_048_576,
            max_logprobs: 20,
            model_vocab_size: 163_840,
            tokenizer_vocab_size: 163_840,
        },
        StructuredOutputBackend::Xgrammar,
        ids.len() as u32,
        tokenizer.as_ref(),
    )
    .map_err(|_| json!({"stage":"sampling"}))?;
    let mut controls = json!({"enabled":channel == "think","effort":effort});
    if let Some(value) = kwargs.get("keep") {
        controls["keep"] = value.clone();
    }
    Ok(json!({
        "channel":channel, "controls":controls, "stage":"prepared",
        "observed":{
            "normalized_keep":keep, "rendered_channel":channel, "rendered_effort":effort,
            "temperature":sampling.temperature, "top_p":sampling.top_p,
            "presence_penalty":sampling.presence_penalty, "frequency_penalty":sampling.frequency_penalty,
            "n":n
        },
        "history_nonempty":history, "max_tokens":sampling.max_tokens,
        "normalized_effort":kwargs.get("reasoning_effort").or_else(||kwargs.get("thinking_effort")),
        "fallback_effort":chat.chat_options.reasoning_effort,
    }))
}

#[tokio::test]
async fn observe() {
    for line in std::io::stdin().lock().lines() {
        let input: Value = serde_json::from_str(&line.unwrap()).expect("JSONL input");
        let mut output = inspect(&input["request"]).await.unwrap_or_else(|e| e);
        output["id"] = input["id"].clone();
        println!("\nKVH_JSON\t{output}");
    }
}
