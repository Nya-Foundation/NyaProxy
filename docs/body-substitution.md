# Body substitution

Rules that set or remove fields in a JSON request body before it is sent
upstream. Use them to apply defaults, enforce limits, or drop parameters a
provider does not accept.

```yaml
apis:
  openai:
    request_body_substitution:
      enabled: true
      rules:
        - name: Default model
          operation: set
          path: model
          value: gpt-4o-mini
          conditions:
            - field: model
              operator: nexists

        - name: Cap temperature
          operation: set
          path: temperature
          value: 0.7
          conditions:
            - field: temperature
              operator: gt
              value: 0.7

        - name: Drop the user field
          operation: remove
          path: user
```

Rules run in order, and each sees the result of the ones before it. They
apply only to requests with a JSON content type whose body is an object or an
array; any other body is forwarded untouched. A rule that cannot be applied
is skipped.

## Rules

| Field | Meaning |
|---|---|
| `name` | A label for the rule |
| `operation` | `set` or `remove` |
| `path` | The field to change |
| `value` | The value to set. Not used by `remove` |
| `conditions` | Optional. The rule applies only when every condition holds |

### Paths

A path is a list of keys separated by dots, with `[n]` for array positions:
`parameters.width`, `messages[0].content`. An empty path, or `$`, is the
whole body.

`set` creates whatever is missing along the way, objects for keys and arrays
for positions. Setting a position beyond the end of an array fills the gap
with `null`; it does not insert or shift elements.

`remove` deletes a key or an array element. A field that is absent or `null`
is left alone.

### Values

A value can be any JSON value. Inside strings, `${{path}}` refers to the
request body, where `path` is a [JMESPath](https://jmespath.org) expression:

```yaml
- name: Copy the model into metadata
  operation: set
  path: metadata.requested_model
  value: "${{model}}"

- name: Label the request
  operation: set
  path: metadata.label
  value: "model=${{model}} messages=${{length(messages)}}"
```

A string that is one reference becomes the referenced value with its type
kept, so `"${{messages}}"` yields the array. References inside a longer
string are inserted as text; a missing value becomes an empty string.

## Conditions

```yaml
conditions:
  - field: parameters.steps   # a JMESPath expression
    operator: gt
    value: 28
```

| Operator | Holds when the field |
|---|---|
| `eq`, `ne` | equals, or does not equal, the value |
| `gt`, `ge`, `lt`, `le` | is a number greater or less than the value |
| `between`, `nbetween` | is a number inside, or outside, `[min, max]` inclusive |
| `in`, `nin` | is, or is not, one of a list of values |
| `contains`, `ncontains` | has, or lacks, the value as a substring, a list item, or an object key |
| `startswith`, `endswith` | is a string that starts or ends with the value |
| `like`, `nlike` | is a string that matches, or does not match, a pattern where `%` is any run of characters and `_` is one |
| `exists`, `notnull` | is present and not `null` |
| `nexists`, `isnull` | is absent or `null` |

The string and number operators fail on a field of any other type, in their
negated forms as well: `nlike` does not hold for a number.

## Example: NovelAI limits

The [NovelAI example](https://github.com/Nya-Foundation/NyaProxy/blob/main/configs/novelai.yaml)
keeps every image request within the free limits of the Opus tier:

```yaml
- name: Limit generation steps
  operation: set
  path: parameters.steps
  value: 28
  conditions:
    - field: parameters.steps
      operator: gt
      value: 28

- name: Limit image width
  operation: set
  path: parameters.width
  value: 832
  conditions:
    - field: parameters.width
      operator: nin
      value: [512, 640, 768, 832, 1024, 1216]
```
