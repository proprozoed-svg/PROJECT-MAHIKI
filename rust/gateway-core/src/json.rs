//! Minimal JSON reader for the vector files and policy text. No dependencies.
//! Accepts what Python's json.loads accepts for these inputs (including NaN and Infinity).
//! Duplicate object keys are an error, reported as the first repeated key, as in policy.py.
//! Nesting limit: MAX_DEPTH (20000). Python accepts about 8100 levels inside the 16 KB policy cap. Nesting is iterative, so depth costs heap, not stack.

pub const MAX_DEPTH: usize = 20_000;

#[derive(Debug, Clone, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    /// The number text as written. Use `num_value` or `num_is_int`.
    Num(String),
    Str(String),
    Arr(Vec<Json>),
    Obj(Vec<(String, Json)>),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ParseError {
    Syntax,
    TooDeep,
    DuplicateKey(String),
}

impl Json {
    pub fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Obj(fields) => fields.iter().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }
    pub fn as_str(&self) -> Option<&str> {
        match self {
            Json::Str(s) => Some(s),
            _ => None,
        }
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
    Obj(Vec<(String, Json)>, String),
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
        let text = std::str::from_utf8(s).map_err(|_| ParseError::Syntax)?;
        let v = u32::from_str_radix(text, 16).map_err(|_| ParseError::Syntax)?;
        self.i += 4;
        Ok(v)
    }

    fn string(&mut self) -> Result<String, ParseError> {
        self.i += 1; // opening quote
        let mut out: Vec<u8> = Vec::new();
        loop {
            let c = *self.b.get(self.i).ok_or(ParseError::Syntax)?;
            self.i += 1;
            match c {
                b'"' => break,
                0..=0x1f => return Err(ParseError::Syntax),
                b'\\' => {
                    let e = *self.b.get(self.i).ok_or(ParseError::Syntax)?;
                    self.i += 1;
                    let ch = match e {
                        b'"' => '"',
                        b'\\' => '\\',
                        b'/' => '/',
                        b'b' => '\u{8}',
                        b'f' => '\u{c}',
                        b'n' => '\n',
                        b'r' => '\r',
                        b't' => '\t',
                        b'u' => {
                            let hi = self.hex4()?;
                            if (0xD800..0xDC00).contains(&hi) && self.b.get(self.i..self.i + 2) == Some(b"\\u") {
                                self.i += 2;
                                let lo = self.hex4()?;
                                if !(0xDC00..0xE000).contains(&lo) {
                                    return Err(ParseError::Syntax);
                                }
                                let cp = 0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00);
                                char::from_u32(cp).ok_or(ParseError::Syntax)?
                            } else {
                                char::from_u32(hi).ok_or(ParseError::Syntax)? // lone surrogates are not supported
                            }
                        }
                        _ => return Err(ParseError::Syntax),
                    };
                    let mut buf = [0u8; 4];
                    out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
                }
                _ => out.push(c),
            }
        }
        String::from_utf8(out).map_err(|_| ParseError::Syntax)
    }

    /// An object key, then the colon, with whitespace around it.
    fn key(&mut self) -> Result<String, ParseError> {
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

pub fn parse(text: &str) -> Result<Json, ParseError> {
    let mut p = Parser { b: text.as_bytes(), i: 0 };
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
        assert_eq!(parse(r#"{"a":1,"a":2}"#), Err(ParseError::DuplicateKey("a".into())));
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
        assert_eq!(parse(r#""\u00e9\ud83d\ude00""#).unwrap(), Json::Str("é😀".into()));
    }
}
