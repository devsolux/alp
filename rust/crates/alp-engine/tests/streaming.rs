//! `InferenceEngine::stream` of every HTTP engine against a local stub server.
//!
//! The stub sends each item of `chunks` as one HTTP chunk, which reqwest
//! hands to the engine as one piece, so the tests decide where the network
//! cuts the reply.

use alp_core::error::EngineError;
use alp_core::{ALPError, Message};
use alp_engine::{
    InferenceEngine, LlamaCppEngine, OllamaEngine, OpenAICompatEngine, SGLangEngine, VLLMEngine,
};
use futures::StreamExt;
use serde_json::json;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};

/// How one engine is built and what its server sends.
struct Backend {
    name: &'static str,
    build: fn(&str) -> Box<dyn InferenceEngine>,
    /// One event carrying a piece of text.
    event: fn(&str) -> String,
    /// The event that ends a reply.
    end: &'static str,
    /// An error the server reports inside the reply.
    failure: &'static str,
}

fn openai_event(text: &str) -> String {
    let event = json!({"choices": [{"delta": {"content": text}}], "error": null});
    format!("data: {event}\n\n")
}

const OPENAI_END: &str = "data: [DONE]\n\n";
const OPENAI_FAILURE: &str = "data: {\"error\": {\"message\": \"out of memory\"}}\n\n";

const BACKENDS: [Backend; 5] = [
    Backend {
        name: "openai_compat",
        build: |host| Box::new(OpenAICompatEngine::lmstudio(host)),
        event: openai_event,
        end: OPENAI_END,
        failure: OPENAI_FAILURE,
    },
    Backend {
        name: "vllm",
        build: |host| Box::new(VLLMEngine::from_host(host)),
        event: openai_event,
        end: OPENAI_END,
        failure: OPENAI_FAILURE,
    },
    Backend {
        name: "sglang",
        build: |host| Box::new(SGLangEngine::from_host(host)),
        event: openai_event,
        end: OPENAI_END,
        failure: OPENAI_FAILURE,
    },
    Backend {
        name: "llamacpp_native",
        build: |host| Box::new(LlamaCppEngine::from_host(host)),
        event: |text| format!("data: {}\n\n", json!({"content": text, "stop": false})),
        end: "data: {\"content\": \"\", \"stop\": true}\n\n",
        failure: OPENAI_FAILURE,
    },
    Backend {
        name: "ollama",
        build: |host| Box::new(OllamaEngine::new(host, 30.0)),
        event: |text| {
            let event = json!({"message": {"content": text}, "done": false});
            format!("{event}\n")
        },
        end: "{\"message\": {\"content\": \"\"}, \"done\": true}\n",
        failure: "{\"error\": \"out of memory\"}\n",
    },
];

/// Read one request, so closing the connection afterwards does not reset it.
fn read_request(stream: &TcpStream) {
    let mut reader = BufReader::new(stream);
    let mut length = 0;
    loop {
        let mut line = String::new();
        reader.read_line(&mut line).unwrap();
        let line = line.trim().to_lowercase();
        if line.is_empty() {
            break;
        }
        if let Some(value) = line.strip_prefix("content-length:") {
            length = value.trim().parse().unwrap();
        }
    }
    reader.read_exact(&mut vec![0; length]).unwrap();
}

/// Answer one request with `chunks` and return the server's address. Without
/// `complete` the connection closes in the middle of the body.
fn serve(chunks: Vec<Vec<u8>>, complete: bool) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let host = format!("http://{}", listener.local_addr().unwrap());
    std::thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        read_request(&stream);
        let mut reply =
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n".to_vec();
        for chunk in chunks {
            write!(reply, "{:x}\r\n", chunk.len()).unwrap();
            reply.extend(chunk);
            reply.extend(b"\r\n");
        }
        if complete {
            reply.extend(b"0\r\n\r\n");
        }
        stream.write_all(&reply).unwrap();
    });
    host
}

/// Everything the engine's stream yields for a reply, errors as their message.
fn stream(backend: &Backend, chunks: Vec<Vec<u8>>, complete: bool) -> Vec<Result<String, String>> {
    let engine = (backend.build)(&serve(chunks, complete));
    // The engine owns a blocking reqwest client, which must be dropped
    // outside the runtime.
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let tokens = engine
            .stream(&[Message::user("hi")], "m", 0.0, 16, None)
            .await
            .unwrap();
        tokens
            .map(|item| {
                item.map_err(|error| match error {
                    ALPError::Engine(EngineError::Streaming(message)) => message,
                    other => panic!("{}: unexpected {other:?}", backend.name),
                })
            })
            .collect()
            .await
    })
}

fn ok(tokens: &[&str]) -> Vec<Result<String, String>> {
    tokens.iter().map(|t| Ok(t.to_string())).collect()
}

#[test]
fn every_event_of_a_network_chunk_is_yielded() {
    for backend in &BACKENDS {
        let event = backend.event;
        let body = [event("one"), event(" two"), event(" three")].concat() + backend.end;
        let items = stream(backend, vec![body.into_bytes()], true);
        assert_eq!(items, ok(&["one", " two", " three"]), "{}", backend.name);
    }
}

#[test]
fn events_and_characters_split_across_chunks_are_joined() {
    for backend in &BACKENDS {
        let event = backend.event;
        let body = [event("ş 😀"), event("né")].concat() + backend.end;
        // One byte per chunk cuts every event and every character.
        let bytes = body.bytes().map(|b| vec![b]).collect();
        let items = stream(backend, bytes, true);
        assert_eq!(items, ok(&["ş 😀", "né"]), "{}", backend.name);
    }
}

#[test]
fn a_last_event_without_a_newline_is_yielded() {
    for backend in &BACKENDS {
        let event = backend.event;
        let last = event("last").trim_end().to_string();
        let chunks = vec![event("first").into_bytes(), last.into_bytes()];
        let items = stream(backend, chunks, true);
        assert_eq!(items, ok(&["first", "last"]), "{}", backend.name);
    }
}

#[test]
fn the_end_event_ends_the_stream() {
    for backend in &BACKENDS {
        let event = backend.event;
        let body = event("text") + backend.end + &event("after the end");
        let items = stream(backend, vec![body.into_bytes()], true);
        assert_eq!(items, ok(&["text"]), "{}", backend.name);
    }
}

#[test]
fn a_lost_connection_keeps_the_text_before_it_and_ends_with_an_error() {
    for backend in &BACKENDS {
        let event = backend.event;
        let cut = &event("never finished")[..20];
        let body = [event("one"), event(" two"), cut.to_string()].concat();
        let items = stream(backend, vec![body.into_bytes()], false);
        assert_eq!(items[..2], ok(&["one", " two"]), "{}", backend.name);
        assert_eq!(items.len(), 3, "{}: {items:?}", backend.name);
        assert!(items[2].is_err(), "{}: {items:?}", backend.name);
    }
}

#[test]
fn an_error_event_ends_the_stream_with_its_message() {
    for backend in &BACKENDS {
        let event = backend.event;
        let body = event("one") + backend.failure + &event("two");
        let items = stream(backend, vec![body.into_bytes()], true);
        assert_eq!(items.len(), 2, "{}: {items:?}", backend.name);
        assert_eq!(items[0], Ok("one".to_string()), "{}", backend.name);
        let error = items[1].as_ref().unwrap_err();
        assert!(error.contains("out of memory"), "{}: {error}", backend.name);
    }
}

#[test]
fn sse_comments_crlf_and_a_missing_space_are_accepted() {
    for backend in BACKENDS.iter().filter(|b| b.name != "ollama") {
        let event = backend.event;
        let one = event("one").replace('\n', "\r\n");
        let two = event("two").replace("data: ", "data:");
        let body = format!(": keep-alive\n\nevent: message\n{one}{two}{}", backend.end);
        let items = stream(backend, vec![body.into_bytes()], true);
        assert_eq!(items, ok(&["one", "two"]), "{}", backend.name);
    }
}

#[test]
fn an_engine_given_an_ip_address_and_a_port_reaches_the_server() {
    // The trailing digits of the address were taken for a port and cut off:
    // http://127.0.0.1 became http://127.0.0.
    type Build = fn(&str, u16) -> Box<dyn InferenceEngine>;
    let engines: [Build; 3] = [
        |host, port| Box::new(VLLMEngine::new(host, port, None, 5.0)),
        |host, port| Box::new(SGLangEngine::new(host, port, 5.0)),
        |host, port| Box::new(LlamaCppEngine::new(host, port, 5.0)),
    ];
    for build in engines {
        let server = serve(vec![b"{}".to_vec()], true);
        let (address, port) = server.rsplit_once(':').unwrap();
        let engine = build(address, port.parse().unwrap());
        let messages = [Message::user("hi")];
        let reply = engine.generate(&messages, "m", 0.0, 16, None);
        assert!(reply.is_ok(), "{}: {reply:?}", engine.engine_id());
    }
}

#[test]
fn an_api_key_that_is_no_header_value_is_an_error() {
    // The key used to be unwrapped into the header, so a trailing newline
    // from a key file panicked.
    let key = || Some("sk-secret\n".to_string());
    let engines: [Box<dyn InferenceEngine>; 2] = [
        Box::new(OpenAICompatEngine::new(
            "nexa",
            "http://localhost:9",
            key(),
            5.0,
        )),
        Box::new(VLLMEngine::new("http://localhost", 9, key(), 5.0)),
    ];
    let runtime = tokio::runtime::Runtime::new().unwrap();
    for engine in &engines {
        let messages = [Message::user("hi")];
        let errors = [
            engine.generate(&messages, "m", 0.0, 16, None).err(),
            engine.list_models().err(),
            runtime
                .block_on(engine.stream(&messages, "m", 0.0, 16, None))
                .err(),
        ];
        for error in errors {
            let message = error.expect("the key is rejected").to_string();
            assert!(message.contains("API key"), "{message}");
            assert!(!message.contains("sk-secret"), "{message}");
        }
        assert!(!engine.health());
    }
}
