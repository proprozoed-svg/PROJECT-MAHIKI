//! Minimal JSON reader for the vector files and policy text. No dependencies.
//! Accepts what Python's json.loads accepts for these inputs: NaN, Infinity, and lone surrogate escapes.
//! Strings are kept as code points, so a lone surrogate (which Rust String cannot hold) survives.
//! Duplicate object keys are an error, reported as the first repeated key, as in policy.py.
//! Nesting: MAX_DEPTH is Python's observed json.loads limit (first RecursionError at 9,999 levels).
//! Under the 16 KB policy cap the deepest input is 8,192 levels, so the limit is not reached there.

/// A JSON string as code points. Lone surrogates appear as 0xD800..=0xDFFF.
pub type Text = Vec<u32>;

pub const MAX_DEPTH: usize = 9_999;

#[derive(Debug, Clone, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    /// The number text as written. Use `num_value` or `num_is_int`.
    Num(String),
    Str(Text),
    Arr(Vec<Json>),
    Obj(Vec<(Text, Json)>),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ParseError {
    Syntax,
    TooDeep,
    DuplicateKey(Text),
}

/// Text from a &str, code point by code point.
pub fn text(s: &str) -> Text {
    s.chars().map(|c| c as u32).collect()
}

pub fn eq_str(t: &[u32], s: &str) -> bool {
    t.iter().copied().eq(s.chars().map(|c| c as u32))
}

/// A String for text that has no lone surrogates. Surrogates become U+FFFD.
pub fn lossy(t: &[u32]) -> String {
    t.iter().map(|&c| char::from_u32(c).unwrap_or('\u{FFFD}')).collect()
}

pub fn has_surrogate(t: &[u32]) -> bool {
    t.iter().any(|&c| (0xD800..=0xDFFF).contains(&c))
}

impl Json {
    pub fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Obj(fields) => fields.iter().find(|(k, _)| eq_str(k, key)).map(|(_, v)| v),
            _ => None,
        }
    }
    pub fn as_str(&self) -> Option<&Text> {
        match self {
            Json::Str(s) => Some(s),
            _ => None,
        }
    }
    /// The string as a Rust String, for vectors whose strings are ASCII.
    pub fn as_string(&self) -> Option<String> {
        self.as_str().map(|t| lossy(t))
    }
    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Json::Bool(b) => Some(*b),
            _ => None,
        }
    }
    pub fn as_array(&self) -> Option<&Vec<Json>> {
        match self {
            Json::Arr(a) => Some(a),
            _ => None,
        }
    }
    /// The numeric value as a float. NaN and infinities are returned as they are.
    pub fn num_value(&self) -> Option<f64> {
        match self {
            Json::Num(s) => match s.as_str() {
                "NaN" => Some(f64::NAN),
                "Infinity" => Some(f64::INFINITY),
                "-Infinity" => Some(f64::NEG_INFINITY),
                other => other.parse::<f64>().ok(),
            },
            _ => None,
        }
    }
    /// True for a JSON integer (no fraction, no exponent), as Python's isinstance(x, int) sees it.
    pub fn num_is_int(&self) -> bool {
        match self {
            Json::Num(s) => s.bytes().all(|c| c.is_ascii_digit() || c == b'-'),
            _ => false,
        }
    }
}

struct Parser<'a> {
    b: &'a [u8],
    i: usize,
}

/// An open array or object while parsing. The stack holds them, so nesting never uses the call stack.
enum Frame {
    Arr(Vec<Json>),
    Obj(Vec<(Text, Json)>, Text),
}

impl<'a> Parser<'a> {
    fn ws(&mut self) {
        while matches!(self.b.get(self.i), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.i += 1;
        }
    }

    fn lit(&mut self, word: &str, v: Json) -> Result<Json, ParseError> {
        if self.b[self.i..].starts_with(word.as_bytes()) {
            self.i += word.len();
            Ok(v)
        } else {
            Err(ParseError::Syntax)
        }
    }

    fn digits(&mut self) -> usize {
        let start = self.i;
        while matches!(self.b.get(self.i), Some(b'0'..=b'9')) {
            self.i += 1;
        }
        self.i - start
    }

    fn number(&mut self) -> Result<Json, ParseError> {
        let start = self.i;
        if self.b.get(self.i) == Some(&b'-') {
            self.i += 1;
        }
        match self.b.get(self.i) {
            Some(b'0') => self.i += 1,
            Some(b'1'..=b'9') => {
                self.digits();
            }
            _ => return Err(ParseError::Syntax),
        }
        if self.b.get(self.i) == Some(&b'.') {
            self.i += 1;
            if self.digits() == 0 {
                return Err(ParseError::Syntax);
            }
        }
        if matches!(self.b.get(self.i), Some(b'e' | b'E')) {
            self.i += 1;
            if matches!(self.b.get(self.i), Some(b'+' | b'-')) {
                self.i += 1;
            }
            if self.digits() == 0 {
                return Err(ParseError::Syntax);
            }
        }
        let text = std::str::from_utf8(&self.b[start..self.i]).map_err(|_| ParseError::Syntax)?;
        Ok(Json::Num(text.to_string()))
    }

    fn hex4(&mut self) -> Result<u32, ParseError> {
        let s = self.b.get(self.i..self.i + 4).ok_or(ParseError::Syntax)?;
        if !s.iter().all(|c| c.is_ascii_hexdigit()) {
            return Err(ParseError::Syntax);
        }
        let text = std::str::from_utf8(s).map_err(|_| ParseError::Syntax)?;
        let v = u32::from_str_radix(text, 16).map_err(|_| ParseError::Syntax)?;
        self.i += 4;
        Ok(v)
    }

    fn string(&mut self) -> Result<Text, ParseError> {
        self.i += 1; // opening quote
        let mut out: Text = Vec::new();
        loop {
            let c = *self.b.get(self.i).ok_or(ParseError::Syntax)?;
            match c {
                b'"' => {
                    self.i += 1;
                    break;
                }
                0..=0x1f => return Err(ParseError::Syntax),
                b'\\' => {
                    self.i += 1;
                    let e = *self.b.get(self.i).ok_or(ParseError::Syntax)?;
                    self.i += 1;
                    let cp: u32 = match e {
                        b'"' => 0x22,
                        b'\\' => 0x5c,
                        b'/' => 0x2f,
                        b'b' => 0x08,
                        b'f' => 0x0c,
                        b'n' => 0x0a,
                        b'r' => 0x0d,
                        b't' => 0x09,
                        b'u' => {
                            let hi = self.hex4()?;
                            if (0xD800..0xDC00).contains(&hi) && self.b.get(self.i..self.i + 2) == Some(b"\\u") {
                                // A high surrogate followed by a low one is one code point. Otherwise both stay as they are.
                                let save = self.i;
                                self.i += 2;
                                let lo = self.hex4()?;
                                if (0xDC00..0xE000).contains(&lo) {
                                    0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00)
                                } else {
                                    self.i = save;
                                    hi
                                }
                            } else {
                                hi
                            }
                        }
                        _ => return Err(ParseError::Syntax),
                    };
                    out.push(cp);
                }
                _ if c < 0x80 => {
                    out.push(c as u32);
                    self.i += 1;
                }
                _ => {
                    // A multi-byte character from valid UTF-8 input.
                    let len = if c >= 0xF0 { 4 } else if c >= 0xE0 { 3 } else { 2 };
                    let bytes = self.b.get(self.i..self.i + len).ok_or(ParseError::Syntax)?;
                    let s = std::str::from_utf8(bytes).map_err(|_| ParseError::Syntax)?;
                    out.push(s.chars().next().ok_or(ParseError::Syntax)? as u32);
                    self.i += len;
                }
            }
        }
        Ok(out)
    }

    /// An object key, then the colon, with whitespace around it.
    fn key(&mut self) -> Result<Text, ParseError> {
        if self.b.get(self.i) != Some(&b'"') {
            return Err(ParseError::Syntax);
        }
        let k = self.string()?;
        self.ws();
        if self.b.get(self.i) != Some(&b':') {
            return Err(ParseError::Syntax);
        }
        self.i += 1;
        self.ws();
        Ok(k)
    }
}

pub fn parse(src: &str) -> Result<Json, ParseError> {
    let mut p = Parser { b: src.as_bytes(), i: 0 };
    let mut stack: Vec<Frame> = Vec::new();
    p.ws();
    'value: loop {
        // Read the start of one value (whitespace already skipped).
        let mut v = match p.b.get(p.i) {
            None => return Err(ParseError::Syntax),
            Some(b'{') => {
                if stack.len() >= MAX_DEPTH {
                    return Err(ParseError::TooDeep);
                }
                p.i += 1;
                p.ws();
                if p.b.get(p.i) == Some(&b'}') {
                    p.i += 1;
                    Json::Obj(Vec::new())
                } else {
                    let key = p.key()?;
                    stack.push(Frame::Obj(Vec::new(), key));
                    continue 'value;
                }
            }
            Some(b'[') => {
                if stack.len() >= MAX_DEPTH {
                    return Err(ParseError::TooDeep);
                }
                p.i += 1;
                p.ws();
                if p.b.get(p.i) == Some(&b']') {
                    p.i += 1;
                    Json::Arr(Vec::new())
                } else {
                    stack.push(Frame::Arr(Vec::new()));
                    continue 'value;
                }
            }
            Some(b'"') => Json::Str(p.string()?),
            Some(b't') => p.lit("true", Json::Bool(true))?,
            Some(b'f') => p.lit("false", Json::Bool(false))?,
            Some(b'n') => p.lit("null", Json::Null)?,
            Some(b'N') => p.lit("NaN", Json::Num("NaN".into()))?,
            Some(b'I') => p.lit("Infinity", Json::Num("Infinity".into()))?,
            Some(b'-') if p.b[p.i..].starts_with(b"-Infinity") => p.lit("-Infinity", Json::Num("-Infinity".into()))?,
            Some(b'-' | b'0'..=b'9') => p.number()?,
            Some(_) => return Err(ParseError::Syntax),
        };
        // A value is complete: attach it to its parent, closing containers as they end.
        loop {
            p.ws();
            match stack.last_mut() {
                None => {
                    if p.i != p.b.len() {
                        return Err(ParseError::Syntax);
                    }
                    return Ok(v);
                }
                Some(Frame::Arr(items)) => {
                    items.push(v);
                    match p.b.get(p.i) {
                        Some(b',') => {
                            p.i += 1;
                            p.ws();
                            continue 'value;
                        }
                        Some(b']') => {
                            p.i += 1;
                            let Some(Frame::Arr(items)) = stack.pop() else { unreachable!() };
                            v = Json::Arr(items);
                        }
                        _ => return Err(ParseError::Syntax),
                    }
                }
                Some(Frame::Obj(pairs, key)) => {
                    let k = std::mem::take(key);
                    pairs.push((k, v));
                    match p.b.get(p.i) {
                        Some(b',') => {
                            p.i += 1;
                            p.ws();
                            let next = p.key()?;
                            if let Some(Frame::Obj(_, key)) = stack.last_mut() {
                                *key = next;
                            }
                            continue 'value;
                        }
                        Some(b'}') => {
                            p.i += 1;
                            let Some(Frame::Obj(pairs, _)) = stack.pop() else { unreachable!() };
                            // Duplicates are checked when the object closes, in order, like Python's object_pairs_hook.
                            for (n, (k, _)) in pairs.iter().enumerate() {
                                if pairs[..n].iter().any(|(earlier, _)| earlier == k) {
                                    return Err(ParseError::DuplicateKey(k.clone()));
                                }
                            }
                            v = Json::Obj(pairs);
                        }
                        _ => return Err(ParseError::Syntax),
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod unit {
    use super::*;

    #[test]
    fn duplicate_keys_are_reported_in_order() {
        assert_eq!(parse(r#"{"a":1,"a":2}"#), Err(ParseError::DuplicateKey(text("a"))));
    }

    #[test]
    fn syntax_errors() {
        for bad in ["", "{", "{\"a\":1,}", "[1,]", "{} x", "\u{feff}{}", "01", "1.", "\"a\tb\""] {
            assert_eq!(parse(bad), Err(ParseError::Syntax), "{bad:?}");
        }
    }

    #[test]
    fn numbers_and_nan() {
        assert_eq!(parse("1.0").unwrap().num_value(), Some(1.0));
        assert!(!parse("1.0").unwrap().num_is_int());
        assert!(parse("2").unwrap().num_is_int());
        assert!(parse("NaN").unwrap().num_value().unwrap().is_nan());
    }

    #[test]
    fn escapes_and_surrogates() {
        assert_eq!(parse(r#""\u00e9\ud83d\ude00""#).unwrap(), Json::Str(text("é😀")));
        // A lone surrogate is kept as its own code point, as Python keeps it.
        assert_eq!(parse(r#""\ud800""#).unwrap(), Json::Str(vec![0xD800]));
        assert_eq!(parse(r#""\ud800\u0041""#).unwrap(), Json::Str(vec![0xD800, 0x41]));
    }
}
