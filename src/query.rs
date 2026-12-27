// std imports
use std::{
    io::{BufRead, BufReader, Read},
    ops::{BitAnd, BitOr, Not},
    sync::{Arc, LazyLock},
};

// third-party imports
use closure::closure;
use pest::{Parser, iterators::Pair};
use pest_derive::Parser;
use wildtext::Pattern;

// local imports
use crate::{
    error::{Error, Result},
    level::RelaxedLevel,
    model::{
        FieldFilter, FieldFilterKey, Level, Number, NumericOp, Record, RecordFilter, RecordFilterNone, SetValue,
        ValueMatchPolicy,
    },
    model::{FieldFilterFlag, FieldFilterFlags},
};

// ---

#[derive(Parser)]
#[grammar = "query.pest"]
pub struct QueryParser;

#[derive(Clone)]
pub struct Query {
    filter: Arc<dyn RecordFilter + Sync + Send>,
}

impl Query {
    pub fn parse(str: impl AsRef<str>) -> Result<Self> {
        let mut pairs = QueryParser::parse(Rule::input, str.as_ref())?;
        expression(pairs.next().unwrap())
    }

    pub fn and(self, rhs: Query) -> Query {
        Query::new(OpAnd { lhs: self, rhs })
    }

    pub fn or(self, rhs: Query) -> Query {
        Query::new(OpOr { lhs: self, rhs })
    }

    pub fn new<F: RecordFilter + Sync + Send + 'static>(filter: F) -> Self {
        Self {
            filter: Arc::new(filter),
        }
    }
}

impl Not for Query {
    type Output = Query;

    fn not(self) -> Self::Output {
        Query::new(OpNot { arg: self })
    }
}

impl BitAnd for Query {
    type Output = Query;

    fn bitand(self, rhs: Self) -> Self::Output {
        self.and(rhs)
    }
}

impl BitOr for Query {
    type Output = Query;

    fn bitor(self, rhs: Self) -> Self::Output {
        self.or(rhs)
    }
}

impl RecordFilter for Query {
    #[inline]
    fn apply<'a>(&self, record: &Record<'a>) -> bool {
        self.filter.apply(record)
    }
}

impl Default for Query {
    #[inline]
    fn default() -> Self {
        <&Query>::default().clone()
    }
}

impl Default for &'static Query {
    #[inline]
    fn default() -> Self {
        static QUERY_NONE: LazyLock<Query> = LazyLock::new(|| Query::new(RecordFilterNone {}));

        &QUERY_NONE
    }
}

// ---

fn expression(pair: Pair<Rule>) -> Result<Query> {
    match pair.as_rule() {
        Rule::expr_or => binary_op::<OpOr>(pair),
        Rule::expr_and => binary_op::<OpAnd>(pair),
        Rule::expr_not => not(pair),
        Rule::primary => primary(pair),
        _ => unreachable!(),
    }
}

fn binary_op<Op: BinaryOp + Sync + Send + 'static>(pair: Pair<Rule>) -> Result<Query> {
    let mut inner = pair.into_inner();
    let mut result = expression(inner.next().unwrap())?;
    for inner in inner {
        result = Query::new(Op::new(result, expression(inner)?));
    }
    Ok(result)
}

fn not(pair: Pair<Rule>) -> Result<Query> {
    assert_eq!(pair.as_rule(), Rule::expr_not);

    Ok(Query::new(OpNot {
        arg: expression(pair.into_inner().next().unwrap())?,
    }))
}

fn primary(pair: Pair<Rule>) -> Result<Query> {
    assert_eq!(pair.as_rule(), Rule::primary);

    let inner = pair.into_inner().next().unwrap();
    match inner.as_rule() {
        Rule::term => term(inner),
        _ => expression(inner),
    }
}

fn term(pair: Pair<Rule>) -> Result<Query> {
    assert_eq!(pair.as_rule(), Rule::term);

    let inner = pair.into_inner().next().unwrap();
    match inner.as_rule() {
        Rule::field_filter => field_filter(inner),
        Rule::level_filter => level_filter(inner),
        _ => unreachable!(),
    }
}

fn field_filter(pair: Pair<Rule>) -> Result<Query> {
    assert_eq!(pair.as_rule(), Rule::field_filter);

    let inner = pair.into_inner().next().unwrap();
    match inner.as_rule() {
        Rule::field_expr_filter => field_expr_filter(inner),
        Rule::field_exists_filter => field_exists_filter(inner),
        _ => unreachable!(),
    }
}

fn field_expr_filter(pair: Pair<Rule>) -> Result<Query> {
    assert_eq!(pair.as_rule(), Rule::field_expr_filter);

    let mut inner = pair.into_inner();
    let lhs = inner.next().unwrap();

    let (op, has_include_absent_flag) = match inner.next().unwrap().as_rule() {
        Rule::include_absent_flag => (inner.next().unwrap().as_rule(), true),
        v => (v, false),
    };

    let rhs = inner.next().unwrap();

    let (match_policy, negated) = match (op, rhs.as_rule()) {
        (Rule::op_in | Rule::op_not_in, Rule::string_set) => (parse_string_set_policy(rhs)?, op == Rule::op_not_in),
        (Rule::op_equal | Rule::op_not_equal, Rule::string) => {
            (ValueMatchPolicy::Exact(parse_string(rhs)?), op == Rule::op_not_equal)
        }
        (Rule::op_like | Rule::op_not_like, Rule::string) => (
            ValueMatchPolicy::WildCard(Pattern::new(&parse_string(rhs)?)),
            op == Rule::op_not_like,
        ),
        (Rule::op_contain | Rule::op_not_contain, Rule::string) => (
            ValueMatchPolicy::SubString(parse_string(rhs)?),
            op == Rule::op_not_contain,
        ),
        (Rule::op_regex_match | Rule::op_not_regex_match, Rule::string) => (
            ValueMatchPolicy::RegularExpression(parse_string(rhs)?.parse()?),
            op == Rule::op_not_regex_match,
        ),
        (Rule::op_in | Rule::op_not_in, Rule::number_set) => (
            ValueMatchPolicy::Numerically(NumericOp::In(parse_number_set(rhs)?)),
            op == Rule::op_not_in,
        ),
        (Rule::op_equal, Rule::number) => match parse_number(&rhs) {
            Ok(number) => (ValueMatchPolicy::Numerically(NumericOp::Eq(number)), false),
            // A number-shaped literal outside the finite range (e.g.
            // `550e8400`) compares as a string.
            Err(_) => (ValueMatchPolicy::Exact(rhs.as_str().to_owned()), false),
        },
        (Rule::op_not_equal, Rule::number) => match parse_number(&rhs) {
            Ok(number) => (ValueMatchPolicy::Numerically(NumericOp::Ne(number)), false),
            Err(_) => (ValueMatchPolicy::Exact(rhs.as_str().to_owned()), true),
        },
        (Rule::op_ge, Rule::number) => (
            ValueMatchPolicy::Numerically(NumericOp::Ge(parse_number_or_infinity(&rhs))),
            false,
        ),
        (Rule::op_gt, Rule::number) => (
            ValueMatchPolicy::Numerically(NumericOp::Gt(parse_number_or_infinity(&rhs))),
            false,
        ),
        (Rule::op_le, Rule::number) => (
            ValueMatchPolicy::Numerically(NumericOp::Le(parse_number_or_infinity(&rhs))),
            false,
        ),
        (Rule::op_lt, Rule::number) => (
            ValueMatchPolicy::Numerically(NumericOp::Lt(parse_number_or_infinity(&rhs))),
            false,
        ),
        _ => unreachable!(),
    };

    let mut flags = if negated {
        FieldFilterFlag::Negate.into()
    } else {
        FieldFilterFlags::empty()
    };

    if has_include_absent_flag {
        flags |= FieldFilterFlag::IncludeAbsent;
    }

    Ok(Query::new(FieldFilter::new(
        &parse_field_name(lhs)?.borrowed(),
        match_policy,
        flags,
    )))
}

fn field_exists_filter(pair: Pair<Rule>) -> Result<Query> {
    assert_eq!(pair.as_rule(), Rule::field_exists_filter);

    let args = pair.into_inner();

    let mut result: Option<Query> = None;
    for arg in args {
        let field_name = parse_field_name(arg)?;
        let query = Query::new(FieldFilter::new(
            &field_name.borrowed(),
            ValueMatchPolicy::Any,
            FieldFilterFlags::empty(),
        ));
        result = Some(if let Some(prev) = result {
            prev.and(query)
        } else {
            query
        });
    }

    Ok(result.unwrap_or_default())
}

fn level_filter(pair: Pair<Rule>) -> Result<Query> {
    assert_eq!(pair.as_rule(), Rule::level_filter);

    let mut inner = pair.into_inner();

    let op = inner.next().unwrap().as_rule();
    let level = parse_level(inner.next().unwrap())?;
    Ok(match op {
        Rule::op_equal => LevelFilter::query(closure!(clone level, | l | l == level)),
        Rule::op_not_equal => LevelFilter::query(closure!(clone level, | l | l != level)),
        Rule::op_lt => LevelFilter::query(closure!(clone level, | l | l > level)),
        Rule::op_le => LevelFilter::query(closure!(clone level, | l | l >= level)),
        Rule::op_gt => LevelFilter::query(closure!(clone level, | l | l < level)),
        Rule::op_ge => LevelFilter::query(closure!(clone level, | l | l <= level)),
        _ => unreachable!(),
    })
}

fn parse_string(pair: Pair<Rule>) -> Result<String> {
    assert_eq!(pair.as_rule(), Rule::string);

    let inner = pair.into_inner().next().unwrap();
    Ok(match inner.as_rule() {
        Rule::json_string => json::from_str(inner.as_str())?,
        Rule::simple_string => inner.as_str().into(),
        _ => unreachable!(),
    })
}

fn parse_string_set_policy(pair: Pair<Rule>) -> Result<ValueMatchPolicy> {
    assert_eq!(pair.as_rule(), Rule::string_set);

    let inner = pair.into_inner().next().unwrap();
    Ok(match inner.as_rule() {
        Rule::string_set_literal => {
            let values = parse_string_set_literal(inner)?;
            if values.iter().all(|v| matches!(v, SetValue::Text(_))) {
                ValueMatchPolicy::In(
                    values
                        .into_iter()
                        .map(|v| match v {
                            SetValue::Text(s) => s,
                            SetValue::Number(_) => unreachable!(),
                        })
                        .collect(),
                )
            } else {
                ValueMatchPolicy::Numerically(NumericOp::In(values))
            }
        }
        Rule::string_set_file => ValueMatchPolicy::In(parse_string_set_file(inner)?.into_iter().collect()),
        _ => unreachable!(),
    })
}

fn parse_string_set_literal(pair: Pair<Rule>) -> Result<Vec<SetValue>> {
    assert_eq!(pair.as_rule(), Rule::string_set_literal);

    let inner = pair.into_inner();
    inner.map(parse_set_literal_value).collect::<Result<Vec<_>>>()
}

fn parse_set_literal_value(pair: Pair<Rule>) -> Result<SetValue> {
    assert_eq!(pair.as_rule(), Rule::string);

    let inner = pair.into_inner().next().unwrap();
    Ok(match inner.as_rule() {
        // A quoted element always compares as a string.
        Rule::json_string => SetValue::Text(json::from_str(inner.as_str())?),
        Rule::simple_string => {
            let text = inner.as_str();
            // An unquoted element that parses as a finite number compares
            // numerically (so `1` matches `1.0`); anything else, including
            // a number-shaped overflow like `550e8400`, compares as text.
            match text.parse::<Number>() {
                Ok(number) => SetValue::Number(number),
                Err(_) => SetValue::Text(text.to_owned()),
            }
        }
        _ => unreachable!(),
    })
}

fn parse_string_set_file(pair: Pair<Rule>) -> Result<Vec<String>> {
    assert_eq!(pair.as_rule(), Rule::string_set_file);

    let inner = pair.into_inner().next().unwrap();
    let filename = parse_string(inner)?;
    let stream: Box<dyn Read> = if filename == "-" {
        Box::new(std::io::stdin())
    } else {
        Box::new(std::fs::File::open(&filename).map_err(|e| Error::FailedToReadFile {
            path: filename.clone(),
            source: e,
        })?)
    };
    BufReader::new(stream)
        .lines()
        .enumerate()
        .map(|(i, line)| {
            let line = line?;
            if line.starts_with('"') {
                json::from_str(line.as_str()).map_err(|e| Error::FailedToParseJsonLine { line: i + 1, source: e })
            } else {
                Ok(line)
            }
        })
        .collect::<Result<Vec<_>>>()
        .map_err(|e| Error::FailedToLoadFile {
            path: filename.clone(),
            source: Box::new(e),
        })
}

fn parse_number(pair: &Pair<Rule>) -> Result<Number> {
    assert_eq!(pair.as_rule(), Rule::number);

    let inner = pair.as_str();
    inner.parse()
}

fn parse_number_or_infinity(pair: &Pair<Rule>) -> Number {
    // Ordering comparisons keep their overflow semantics: a finite field
    // is always below +infinity and above -infinity.
    parse_number(pair).unwrap_or_else(|_| {
        Number::Float(if pair.as_str().starts_with('-') {
            f64::NEG_INFINITY
        } else {
            f64::INFINITY
        })
    })
}

fn parse_number_set(pair: Pair<Rule>) -> Result<Vec<SetValue>> {
    assert_eq!(pair.as_rule(), Rule::number_set);

    let inner = pair.into_inner();
    Ok(inner
        .map(|p| match parse_number(&p) {
            Ok(number) => SetValue::Number(number),
            // An element outside the finite number range (e.g. `550e8400`)
            // compares as a string.
            Err(_) => SetValue::Text(p.as_str().to_owned()),
        })
        .collect())
}

fn parse_level(pair: Pair<Rule>) -> Result<Level> {
    assert_eq!(pair.as_rule(), Rule::level);

    let mut inner = pair.into_inner();
    let level = parse_string(inner.next().unwrap())?;
    Ok(RelaxedLevel::try_from(level.as_str())?.into())
}

fn parse_field_name(pair: Pair<Rule>) -> Result<FieldFilterKey<String>> {
    assert_eq!(pair.as_rule(), Rule::field_name);

    let inner = pair.into_inner().next().unwrap();
    Ok(match inner.as_rule() {
        Rule::json_string => FieldFilterKey::Custom(json::from_str(inner.as_str())?),
        _ => FieldFilterKey::parse(inner.as_str())?.to_owned(),
    })
}

// ---

trait BinaryOp: RecordFilter {
    fn new(lhs: Query, rhs: Query) -> Self;
}

// ---

struct OpOr {
    lhs: Query,
    rhs: Query,
}

impl RecordFilter for OpOr {
    #[inline]
    fn apply<'a>(&self, record: &Record<'a>) -> bool {
        self.lhs.apply(record) || self.rhs.apply(record)
    }
}

impl BinaryOp for OpOr {
    fn new(lhs: Query, rhs: Query) -> Self {
        Self { lhs, rhs }
    }
}

// ---

struct OpAnd {
    lhs: Query,
    rhs: Query,
}

impl RecordFilter for OpAnd {
    #[inline]
    fn apply<'a>(&self, record: &Record<'a>) -> bool {
        self.lhs.apply(record) && self.rhs.apply(record)
    }
}

impl BinaryOp for OpAnd {
    fn new(lhs: Query, rhs: Query) -> Self {
        Self { lhs, rhs }
    }
}

// ---

struct OpNot {
    arg: Query,
}

impl RecordFilter for OpNot {
    #[inline]
    fn apply<'a>(&self, record: &Record<'a>) -> bool {
        !self.arg.apply(record)
    }
}

// ---

struct LevelFilter<F> {
    f: F,
}

impl<F: Fn(Level) -> bool + Send + Sync + 'static> LevelFilter<F> {
    fn new(f: F) -> Self {
        Self { f }
    }

    fn query(f: F) -> Query {
        Query::new(Self::new(f))
    }
}

impl<F: Fn(Level) -> bool> RecordFilter for LevelFilter<F> {
    #[inline]
    fn apply<'a>(&self, record: &Record<'a>) -> bool {
        record.level.map(&self.f).unwrap_or(false)
    }
}

// ---

#[cfg(test)]
mod tests;
