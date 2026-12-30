//! Single-voice, offline worker. No system audio, sockets, network or files for utterances.
//! Protocol: u32 LE byte length then UTF-8 request or mono 24 kHz PCM16 response.
//! Never commit a partial sentence on failure. An empty reply requests fallback.
//! Based on the public mili-tts frontend and the chibi-tts model APIs.
//! See docs/dependencies.md and docs/notices/mili for the upstream notices.
mod reading;
use chibi_tts::model::{Model, Options};
use std::io::{self, Read, Write};
use zh_frontend::{symbols::symbol_id, FrontendOutput, MiliYomiZh, ZhFrontend};

const HZ: usize = 24_000;
const MAX_BYTES: usize = 4 * 300;
const MAX_SAMPLES: usize = HZ * 60;

fn render(voice: &Model<'_>, parts: &[FrontendOutput], tuned: bool) -> Option<Vec<u8>> {
    let mut pcm = Vec::new();
    let gain = if tuned { 0.33 } else { 1.0 };
    for part in parts {
        let ids: Vec<usize> = part
            .symbols
            .iter()
            .map(|s| symbol_id(s).map(usize::from))
            .collect::<Option<_>>()?;
        if ids.contains(&usize::from(zh_frontend::symbols::SYM_UNK))
            || ids.len() < 3
            || ids.len() > 384
        {
            return None;
        }
        let tones: Vec<_> = part.tones.iter().copied().map(usize::from).collect();
        let options = Options {
            voice: 0,
            speed: 1.,
            pitch_shift: 0.,
            pitch_range: 1.,
            seed: 42,
        };
        let left = MAX_SAMPLES - pcm.len() / 2;
        let audio = voice
            .synthesize::<String>(&ids, &tones, &options, None, None, |durations| {
                if durations.iter().sum::<usize>() > left / voice.config.hop {
                    return Err("duration".into());
                }
                Ok(durations)
            })
            .ok()?
            .audio;
        if audio.len() > left || audio.is_empty() {
            return None;
        }
        pcm.reserve(audio.len() * 2);
        for v in audio {
            if !v.is_finite() {
                return None;
            }
            pcm.extend_from_slice(&(((v * gain).clamp(-1., 1.) * 32767.) as i16).to_le_bytes());
        }
    }
    Some(pcm)
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(1);
    let weights = std::fs::read(args.next().ok_or("voice")?)?;
    let file = chibi_core::gguf::read(&weights)?;
    let voice = Model::new(&file)?;
    if voice.config.sample_rate != HZ as f32 || voice.voices() != 1 {
        return Err("expected single 24 kHz voice".into());
    }
    let reader = args.next().ok_or("reader")?;
    let yomi = if reader == "-" {
        None
    } else {
        Some(MiliYomiZh::from_bytes(&std::fs::read(reader)?)?)
    };
    let mut inspect = false;
    let mut tuned = false;
    for flag in args {
        if flag == "--inspect" {
            inspect = true;
        } else if flag == "--heybox" {
            tuned = true;
        } else {
            return Err("unexpected argument".into());
        }
    }
    let frontend = ZhFrontend::new();
    let (mut input, mut output) = (io::stdin().lock(), io::stdout().lock());
    let mut buf = [0u8; MAX_BYTES];
    output.write_all(b"HB01")?;
    output.flush()?;
    loop {
        let mut prefix = [0; 4];
        if let Err(e) = input.read_exact(&mut prefix) {
            if e.kind() == io::ErrorKind::UnexpectedEof {
                return Ok(());
            }
            return Err(e.into());
        }
        let len = u32::from_le_bytes(prefix) as usize;
        let input_buf = buf.get_mut(..len).ok_or("size")?;
        input.read_exact(input_buf)?;
        let text = std::str::from_utf8(input_buf)?.trim();
        let data = if text.is_empty() || text.chars().count() > 300 {
            Vec::new()
        } else {
            let mut parts = match &yomi {
                Some(y) => frontend.frontend_sentences_with_neural(text, 60, y),
                None => frontend.frontend_sentences(text, 60),
            };
            if tuned {
                for part in &mut parts {
                    reading::apply(text, part);
                }
            }
            if inspect {
                serde_json::to_vec(&parts.iter().map(|p| &p.pinyin).collect::<Vec<_>>())?
            } else {
                render(&voice, &parts, tuned).unwrap_or_default()
            }
        };
        output.write_all(&(data.len() as u32).to_le_bytes())?;
        output.write_all(&data)?;
        output.flush()?;
    }
}

fn main() {
    if run().is_err() {
        std::process::exit(1);
    }
}
