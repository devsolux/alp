//! Cuts the notes of one release out of `CHANGELOG.md`.
//!
//! The build script compiles this file and runs it, and so do the tests of the app. The
//! app itself gets only the result, so no other part of the changelog is in it.

/// What the changelog says about one release.
#[derive(Debug, PartialEq)]
pub(crate) struct Release {
    /// `YYYY-MM-DD`, when the heading names a date.
    pub(crate) date: Option<String>,
    /// The Markdown below the heading, without the addresses of its links.
    pub(crate) notes: String,
}

/// The release under the one heading `## [version]`. The error says why there is none.
pub(crate) fn release(changelog: &str, version: &str) -> Result<Release, &'static str> {
    let text = changelog.replace("\r\n", "\n");
    let lines: Vec<&str> = text.trim_start_matches('\u{feff}').split('\n').collect();
    let kinds = line_kinds(&lines);

    // The headings that begin a section, each with the first line of its text.
    let sections: Vec<(usize, usize)> = kinds
        .iter()
        .enumerate()
        .filter_map(|(index, kind)| match kind {
            Kind::Section { first } => Some((*first, index + 1)),
            _ => None,
        })
        .collect();
    let mut matches = sections
        .iter()
        .enumerate()
        .filter_map(|(at, (first, body))| {
            let (found, rest) = version_heading(lines[*first])?;
            let end = sections.get(at + 1).map_or(lines.len(), |next| next.0);
            (found == version).then_some((*body..end, rest))
        });
    let (body, rest) = matches.next().ok_or("it has no section for this version")?;
    if matches.next().is_some() {
        return Err("it has more than one section for this version");
    }
    if !kinds[body.clone()].contains(&Kind::Text) {
        return Err("the section for this version is empty");
    }

    let kept: Vec<&str> = body
        .filter(|&index| !matches!(kinds[index], Kind::Definition | Kind::Comment))
        .map(|index| lines[index])
        .collect();
    let mut notes = without_addresses(kept.join("\n").trim_matches('\n').trim_end());

    // `[text][label]` is a link only while its label is defined, so a label the notes use
    // stays defined, with no address.
    let used = notes.to_lowercase();
    let mut labels: Vec<&str> = Vec::new();
    for (line, kind) in lines.iter().zip(&kinds) {
        if *kind != Kind::Definition {
            continue;
        }
        let label = definition_label(line).unwrap_or_default();
        if used.contains(&format!("[{}]", label.to_lowercase())) && !labels.contains(&label) {
            labels.push(label);
        }
    }
    for (index, label) in labels.iter().enumerate() {
        notes.push_str(if index == 0 { "\n\n" } else { "\n" });
        notes.push_str(&format!("[{label}]: #"));
    }

    let date = rest.trim_start().strip_prefix("- ").and_then(leading_date);
    Ok(Release { date, notes })
}

/// `## [1.2.3] - 2026-01-31` as `1.2.3` and what follows the bracket.
fn version_heading(line: &str) -> Option<(&str, &str)> {
    let text = line.trim_start().strip_prefix("##")?;
    text.trim_start().strip_prefix('[')?.split_once(']')
}

/// The date a text begins with, if the calendar has that day.
fn leading_date(text: &str) -> Option<String> {
    let date = text.split_whitespace().next()?;
    let shape = date.len() == 10
        && date.bytes().enumerate().all(|(index, byte)| match index {
            4 | 7 => byte == b'-',
            _ => byte.is_ascii_digit(),
        });
    if !shape {
        return None;
    }
    let number = |range: std::ops::Range<usize>| date.get(range)?.parse::<u32>().ok();
    let (year, month, day) = (number(0..4)?, number(5..7)?, number(8..10)?);
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if leap => 29,
        2 => 28,
        _ => 0,
    };
    (1..=days).contains(&day).then(|| date.to_owned())
}

/// What a line is, as far as cutting out a section needs it.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Kind {
    /// The last line of a heading of level 1 or 2. `first` differs from it only for a
    /// heading that is underlined.
    Section {
        first: usize,
    },
    /// A heading below level 2.
    Heading,
    /// `[label]: address`
    Definition,
    /// A line of an HTML comment.
    Comment,
    Blank,
    Text,
}

/// Follows the blocks of Markdown, so that a `#` in code, a quotation, a list item or a
/// comment does not count as a heading.
fn line_kinds(lines: &[&str]) -> Vec<Kind> {
    // The open code fence: its character and length.
    let mut fence: Option<(char, usize)> = None;
    // What ends the open HTML block, and what its lines count as.
    let mut html: Option<(&str, Kind)> = None;
    // Where the text of the open list item begins. Everything from there on is inside it.
    let mut item: Option<usize> = None;
    // Whether the line before is text that this one can continue, and where the paragraph
    // began if a line of `=` or `-` would turn it into a heading.
    let mut open_text = false;
    let mut paragraph: Option<usize> = None;

    let mut kinds = Vec::with_capacity(lines.len());
    for (index, line) in lines.iter().enumerate() {
        let text = line.trim();
        let indent = indentation(line);
        let mut continues = false;
        let mut paragraph_start = None;

        let kind = if let Some((character, length)) = fence {
            let run = text.chars().take_while(|&c| c == character).count();
            if indent < 4 && run >= length && run == text.chars().count() {
                fence = None;
            }
            Kind::Text
        } else if let Some((end, kind)) = html {
            if text.contains(end) {
                html = None;
            }
            kind
        } else if text.is_empty() {
            Kind::Blank
        } else if item.is_some_and(|offset| indent >= offset) {
            continues = true;
            Kind::Text
        } else {
            item = None;
            if indent >= 4 {
                continues = open_text;
                Kind::Text
            } else if let Some(open) = opening_fence(text) {
                fence = Some(open);
                Kind::Text
            } else if let Some((_, end, kind)) = HTML.iter().find(|html| text.starts_with(html.0)) {
                if !text.contains(end) {
                    html = Some((*end, *kind));
                }
                *kind
            } else if let Some(level) = heading_level(text) {
                if level <= 2 {
                    Kind::Section { first: index }
                } else {
                    Kind::Heading
                }
            } else if let Some(first) = paragraph.filter(|_| is_underline(text)) {
                Kind::Section { first }
            } else if is_rule(text) {
                Kind::Text
            } else if !open_text && definition_label(text).is_some() {
                Kind::Definition
            } else {
                continues = true;
                if let Some(offset) = item_offset(text) {
                    item = Some(indent + offset);
                } else if text.starts_with('>') {
                    // Its text is not a paragraph of the changelog itself.
                } else if open_text {
                    paragraph_start = paragraph;
                } else {
                    paragraph_start = Some(index);
                }
                Kind::Text
            }
        };
        open_text = continues;
        paragraph = paragraph_start;
        kinds.push(kind);
    }
    kinds
}

/// The HTML blocks that can hold a line that looks like a heading: how each begins and
/// ends, and what its lines count as.
const HTML: [(&str, &str, Kind); 2] = [
    ("<!--", "-->", Kind::Comment),
    ("<pre", "</pre>", Kind::Text),
];

/// The width of the space before a line's text. A tab reaches to the next multiple of 4.
fn indentation(line: &str) -> usize {
    line.chars()
        .take_while(|c| matches!(c, ' ' | '\t'))
        .fold(0, |width, c| match c {
            '\t' => width / 4 * 4 + 4,
            _ => width + 1,
        })
}

fn opening_fence(text: &str) -> Option<(char, usize)> {
    let character = text.chars().next().filter(|c| matches!(c, '`' | '~'))?;
    let length = text.chars().take_while(|&c| c == character).count();
    let info = &text[length..];
    (length >= 3 && !(character == '`' && info.contains('`'))).then_some((character, length))
}

fn heading_level(text: &str) -> Option<usize> {
    let level = text.bytes().take_while(|&byte| byte == b'#').count();
    let rest = &text[level..];
    ((1..=6).contains(&level) && (rest.is_empty() || rest.starts_with([' ', '\t'])))
        .then_some(level)
}

/// A line of only `=` or only `-`, which makes the paragraph above it a heading.
fn is_underline(text: &str) -> bool {
    text.bytes().all(|byte| byte == b'=') || text.bytes().all(|byte| byte == b'-')
}

/// A line such as `---` or `* * *`.
fn is_rule(text: &str) -> bool {
    let mut marks = text.chars().filter(|c| !c.is_whitespace());
    let Some(first) = marks.next().filter(|c| matches!(c, '-' | '*' | '_')) else {
        return false;
    };
    let mut count = 1;
    marks.all(|c| {
        count += 1;
        c == first
    }) && count >= 3
}

/// Where the text of a list item begins, counted from its marker.
fn item_offset(text: &str) -> Option<usize> {
    let digits = text.bytes().take_while(u8::is_ascii_digit).count();
    let marker = match text.as_bytes().get(digits)? {
        b'-' | b'*' | b'+' if digits == 0 => 1,
        b'.' | b')' if (1..=9).contains(&digits) => digits + 1,
        _ => return None,
    };
    let rest = &text[marker..];
    match indentation(rest) {
        0 if rest.is_empty() => Some(marker + 1),
        0 => None,
        spaces @ 1..=4 => Some(marker + spaces),
        _ => Some(marker + 1),
    }
}

/// The label of a line such as `[1.2.3]: https://example.com`.
fn definition_label(line: &str) -> Option<&str> {
    let (label, address) = line.trim().strip_prefix('[')?.split_once("]:")?;
    let valid = !label.trim().is_empty() && !label.contains(['[', ']']) && !label.starts_with('^');
    (valid && !address.trim().is_empty()).then_some(label)
}

/// Replaces the address of every inline link and image with `#`. Code stays as it is.
fn without_addresses(markdown: &str) -> String {
    let mut result = String::with_capacity(markdown.len());
    let mut rest = markdown;
    let mut open_brackets = 0_usize;
    while let Some(at) = rest.find(['\\', '`', '[', ']']) {
        result.push_str(&rest[..at]);
        rest = &rest[at..];
        let length = match rest.as_bytes()[0] {
            b'\\' => 1 + rest[1..].chars().next().map_or(0, char::len_utf8),
            b'`' => code_length(rest),
            b'[' => {
                open_brackets += 1;
                1
            }
            _ => {
                let closes = open_brackets > 0;
                open_brackets = open_brackets.saturating_sub(1);
                if let Some(address) = rest.strip_prefix("](").filter(|_| closes)
                    && let Some(length) = address_length(address)
                {
                    result.push_str("](#)");
                    rest = &address[length..];
                    continue;
                }
                1
            }
        };
        result.push_str(&rest[..length]);
        rest = &rest[length..];
    }
    result.push_str(rest);
    result
}

/// The length of the code that a text begins with, or of its backticks when no code
/// begins there.
fn code_length(text: &str) -> usize {
    let ticks = text.bytes().take_while(|&byte| byte == b'`').count();
    let mut at = ticks;
    while let Some(start) = text[at..].find('`') {
        at += start;
        let run = text[at..].bytes().take_while(|&byte| byte == b'`').count();
        at += run;
        if run == ticks {
            return at;
        }
    }
    ticks
}

/// The length of a link's address with its closing bracket, if it has one.
fn address_length(text: &str) -> Option<usize> {
    let mut depth = 0;
    let mut escaped = false;
    let mut line_is_blank = false;
    for (index, character) in text.char_indices() {
        if escaped {
            escaped = false;
            continue;
        }
        match character {
            '\\' => escaped = true,
            '(' => depth += 1,
            ')' if depth == 0 => return Some(index + 1),
            ')' => depth -= 1,
            '\n' if line_is_blank => return None,
            _ => {}
        }
        line_is_blank = character == '\n' || (line_is_blank && character.is_whitespace());
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    const CHANGELOG: &str = "\
# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

- UNRELEASED-MARKER

## [1.10.0] - 2026-03-01

### Added

- NEWER-MARKER

## [1.9.0] - 2026-02-03

### Added

- First feature
  over two lines
  - Nested **detail**

### Fixed

- A `bug`

## [1.8.0] - 2026-01-01

- OLDER-MARKER

[Unreleased]: https://git.private.example/compare/v1.10.0...HEAD
[1.10.0]: https://git.private.example/compare/v1.9.0...v1.10.0
[1.9.0]: https://git.private.example/compare/v1.8.0...v1.9.0
";

    const NOTES: &str = "\
### Added

- First feature
  over two lines
  - Nested **detail**

### Fixed

- A `bug`";

    fn notes(changelog: &str, version: &str) -> String {
        release(changelog, version)
            .expect("the release is there")
            .notes
    }

    #[test]
    fn only_the_running_version_is_taken() {
        assert_eq!(
            release(CHANGELOG, "1.9.0"),
            Ok(Release {
                date: Some("2026-02-03".into()),
                notes: NOTES.into()
            })
        );
    }

    #[test]
    fn another_version_selects_other_notes() {
        assert!(notes(CHANGELOG, "1.10.0").contains("NEWER-MARKER"));
        assert!(notes(CHANGELOG, "1.8.0").contains("OLDER-MARKER"));
    }

    #[test]
    fn nothing_replaces_a_missing_release() {
        for version in ["1.9", "1.9.1", "1.9.0-beta.1", "1.9.0+build", "v1.9.0", ""] {
            assert!(release(CHANGELOG, version).is_err(), "{version}");
        }
        assert!(release("", "1.9.0").is_err());
    }

    #[test]
    fn link_definitions_are_not_needed() {
        let start = CHANGELOG
            .find("[Unreleased]: ")
            .expect("the fixture has them");
        assert_eq!(notes(&CHANGELOG[..start], "1.9.0"), NOTES);
    }

    #[test]
    fn the_only_release_may_end_the_file() {
        assert_eq!(
            notes("# Changelog\n\n## [0.1.0]\n\n- Only", "0.1.0"),
            "- Only"
        );
        assert_eq!(notes("## [0.1.0]\n- Only\n\n\n", "0.1.0"), "- Only");
    }

    #[test]
    fn a_prerelease_is_not_the_stable_release() {
        let changelog = "## [2.0.0]\n\n- Stable\n\n## [2.0.0-rc.1]\n\n- Candidate\n";
        assert_eq!(notes(changelog, "2.0.0"), "- Stable");
        assert_eq!(notes(changelog, "2.0.0-rc.1"), "- Candidate");
        assert!(release(changelog, "2.0.0-rc.2").is_err());
    }

    #[test]
    fn a_doubled_release_is_refused() {
        let changelog = "## [1.0.0]\n\n- One\n\n## [1.0.0] - 2026-01-01\n\n- Two\n";
        assert_eq!(
            release(changelog, "1.0.0"),
            Err("it has more than one section for this version")
        );
    }

    #[test]
    fn an_empty_release_is_refused() {
        for body in [
            "",
            "\n\n",
            "\n### Added\n\n",
            "\n<!-- later -->\n",
            "\n[x]: https://a.example\n",
        ] {
            let changelog = format!("## [1.0.0]\n{body}\n## [0.9.0]\n\n- Old\n");
            assert_eq!(
                release(&changelog, "1.0.0"),
                Err("the section for this version is empty"),
                "{body:?}"
            );
        }
    }

    #[test]
    fn a_missing_or_impossible_date_is_left_out() {
        for rest in [
            "",
            " - soon",
            " - 2026-02-29",
            " - 2026-13-01",
            " 2026-01-01",
            " - 2026-1-1",
        ] {
            let found = release(&format!("## [1.0.0]{rest}\n\n- Note\n"), "1.0.0");
            assert_eq!(
                found,
                Ok(Release {
                    date: None,
                    notes: "- Note".into()
                }),
                "{rest:?}"
            );
        }
        let leap = release("## [1.0.0] - 2028-02-29 [YANKED]\n\n- Note\n", "1.0.0");
        assert_eq!(
            leap.map(|release| release.date),
            Ok(Some("2028-02-29".into()))
        );
    }

    #[test]
    fn windows_line_ends_change_nothing() {
        let windows = format!("\u{feff}{}", CHANGELOG.replace('\n', "\r\n"));
        assert_eq!(release(&windows, "1.9.0"), release(CHANGELOG, "1.9.0"));
    }

    #[test]
    fn headings_inside_other_blocks_do_not_end_a_release() {
        let body = "\
```markdown
## [0.9.0]
```

~~~~
~~~
# Still code
~~~~

    ## [0.9.0]

> ## [0.9.0]

- An item

  ## In the item

  ```
  ## [0.9.0]
  ```

1. Numbered
   ## In the item

<pre>
## [0.9.0]
</pre>

#No heading

End.";
        let changelog = format!("## [1.0.0]\n\n{body}\n\n## [0.9.0]\n\n- Old\n");
        assert_eq!(notes(&changelog, "1.0.0"), body);
        assert_eq!(notes(&changelog, "0.9.0"), "- Old");
    }

    #[test]
    fn every_top_level_heading_ends_a_release() {
        for next in [
            "# Archive",
            "## Archive",
            " ## Archive",
            "Archive\n===",
            "Archive\n---",
            "##",
        ] {
            let changelog = format!("## [1.0.0]\n\n- Note\n\n{next}\n\nOTHER-MARKER\n");
            assert_eq!(notes(&changelog, "1.0.0"), "- Note", "{next:?}");
        }
        // A rule is not a heading, and neither is a line below an item's own text.
        for rule in ["Text\n\n---\n\nMore", "- Item\n---\nMore", "***\n\nMore"] {
            let changelog = format!("## [1.0.0]\n\n{rule}\n\n## [0.9.0]\n\n- Old\n");
            assert_eq!(notes(&changelog, "1.0.0"), rule);
        }
    }

    #[test]
    fn comments_stay_out() {
        let changelog = "## [1.0.0]\n\n<!-- release\n## [0.9.0]\n-->\n\n- Note\n";
        assert_eq!(notes(changelog, "1.0.0"), "- Note");
    }

    #[test]
    fn links_keep_their_text_and_lose_their_address() {
        let changelog = "\
## [1.0.0]

- [Inline](https://git.private.example/a_(b) \"title\"), ![shot](https://git.private.example/s.png)
- [By label][docs], [docs][] and [Docs], but not [this]
- `[code](https://shown.example)` and \\[plain](text)

[docs]: https://git.private.example/docs
[unused]: https://git.private.example/unused

## [0.9.0]

- Old
";
        assert_eq!(
            notes(changelog, "1.0.0"),
            "\
- [Inline](#), ![shot](#)
- [By label][docs], [docs][] and [Docs], but not [this]
- `[code](https://shown.example)` and \\[plain](text)

[docs]: #"
        );
    }

    #[test]
    fn unfinished_markdown_is_kept() {
        for note in [
            "a ` b",
            "a ](b)",
            "[a](b",
            "[a](b\n\nc)",
            "ends with \\",
            "`` a ` b",
            "é](ü",
        ] {
            let changelog = format!("## [1.0.0]\n\n{note}\n");
            assert_eq!(notes(&changelog, "1.0.0"), note);
        }
    }

    #[test]
    fn a_long_release_is_complete() {
        let list: String = (1..=1000).map(|n| format!("- Entry {n}\n")).collect();
        let found = notes(&format!("## [1.0.0]\n\n{list}"), "1.0.0");
        assert_eq!(found.lines().count(), 1000);
        assert!(found.ends_with("- Entry 1000"));
    }
}
