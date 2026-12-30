//! Conservative readings for smart-speaker phrases. No substitutions in the
//! text that is shown to the user or sent to the language model.
use zh_frontend::{
    symbols::{parse_pinyin, symbol_str},
    FrontendOutput,
};

fn reading(before: &str, after: &str) -> Option<&'static str> {
    let starts = |words: &[&str]| words.iter().any(|w| after.starts_with(w));
    if starts(&[
        "调高音量",
        "调低音量",
        "调大音量",
        "调小音量",
        "调节音量",
        "调整音量",
    ]) || (starts(&["调到", "调大", "调小", "调高", "调低", "调为", "调至"])
        && ["音量", "音量已", "声音", "声音已", "时间", "时间已"]
            .iter()
            .any(|w| before.ends_with(w)))
    {
        return Some("tiao2");
    }
    if starts(&["系好安全带", "系上安全带", "系安全带"]) {
        return Some("ji4");
    }
    if starts(&["行长"])
        && (before.is_empty() || before.ends_with("银行") || before.ends_with("银行的"))
    {
        return Some("hang2");
    }
    if starts(&["行"]) && before.ends_with("出") && !after.starts_with("行业") {
        return Some("xing2");
    }
    if starts(&["长"])
        && (before.ends_with("首歌") || before.ends_with("时"))
        && after.chars().nth(1).is_some_and(|c| c.is_ascii_digit())
    {
        return Some("chang2");
    }
    if starts(&["单老师", "单先生", "单女士"]) && !before.ends_with('简') {
        return Some("shan4");
    }
    if starts(&["曾老师", "曾先生", "曾女士"]) {
        return Some("zeng1");
    }
    None
}

pub fn apply(text: &str, part: &mut FrontendOutput) {
    let offsets: Vec<_> = text.char_indices().map(|p| p.0).collect();
    let syllables: Vec<_> = part
        .tones
        .iter()
        .enumerate()
        .filter_map(|(i, t)| (*t != 0).then_some(i))
        .collect();
    if syllables.len() != part.pinyin.len()
        || part.symbols.len() != part.symbol_spans.len()
        || part.tones.len() != part.symbols.len()
    {
        return;
    }
    for (n, i) in syllables.into_iter().enumerate() {
        let Some(s) = part.symbol_spans[i] else {
            continue;
        };
        if i == 0
            || s.char_start + 1 != s.char_end
            || part.symbol_spans[i - 1] != Some(s)
            || part.tones[i - 1] != 0
        {
            continue;
        }
        let Some(offset) = offsets.get(s.char_start) else {
            continue;
        };
        let (prev, rest) = text.split_at(*offset);
        let Some(spelling) = reading(prev, rest) else {
            continue;
        };
        let Some(pronunciation) = parse_pinyin(spelling) else {
            continue;
        };
        let Some(initial) = pronunciation.initial else {
            continue;
        };
        part.pinyin[n] = spelling.to_string();
        part.symbols[i - 1] = symbol_str(initial).to_string();
        part.symbols[i] = symbol_str(pronunciation.final_id).to_string();
        part.tones[i] = pronunciation.tone;
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn context_is_specific() {
        assert_eq!(reading("请", "调低音量。"), Some("tiao2"));
        assert_eq!(reading("这首曲", "调低沉"), None);
        assert_eq!(reading("简", "单老师"), None);
        assert_eq!(reading("步", "行长达半小时"), None);
        assert_eq!(reading("银行的", "行长"), Some("hang2"));
    }
    #[test]
    fn updates_only_the_chosen_sound() {
        let f = zh_frontend::ZhFrontend::new();
        let text = "请调高音量。请联系单老师。";
        let mut parts = f.frontend_sentences(text, 60);
        for part in &mut parts {
            apply(text, part);
        }
        assert_eq!(parts[0].pinyin[1], "tiao2");
        assert!(parts[1].pinyin.iter().any(|word| word == "shan4"));
        assert!(parts[1]
            .symbols
            .windows(2)
            .any(|p| p[0] == "sh" && p[1] == "an"));
    }
}
