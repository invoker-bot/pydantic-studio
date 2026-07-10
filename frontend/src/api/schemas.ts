// zod schemas mirroring the JSON API contract.
// Each schema corresponds to one FormNode subclass in
// src/pydantic_studio/tree/nodes.py. Keep this union strict: if the
// backend emits a new node kind, update this file and the renderer
// together instead of silently accepting a partially-rendered node.

import { z } from "zod";

export const VariantOptionSchema = z.object({
  id: z.string(),
  label: z.string(),
  description: z.string().nullable(),
  model_type_name: z.string(),
}).strict();

export const VariantStateSchema = z.object({
  options: z.array(VariantOptionSchema),
  selected_id: z.string(),
  discriminator: z.string().nullable(),
  persistence: z.enum(["metadata", "inline_discriminator"]),
}).strict();

export type VariantStateData = z.infer<typeof VariantStateSchema>;

// Common base fields on every FormNode.
const NodeBase = z.object({
  name: z.string(),
  description: z.string().nullable(),
  required: z.boolean(),
  error: z.string().nullable(),
}).strict();

export const StringNodeSchema = NodeBase.extend({
  kind: z.literal("string"),
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
  min_length: z.number().nullable(),
  max_length: z.number().nullable(),
  pattern: z.string().nullable(),
  multiline: z.boolean(),
  secret: z.boolean(),
});

const IntWireValueSchema = z.union([
  z.number(),
  z.string(),
]).nullable();

export const IntNodeSchema = NodeBase.extend({
  kind: z.literal("int"),
  value: IntWireValueSchema,
  default: IntWireValueSchema,
  target_type_name: z.string(),
  ge: IntWireValueSchema,
  le: IntWireValueSchema,
  gt: IntWireValueSchema,
  lt: IntWireValueSchema,
  multiple_of: IntWireValueSchema,
});

export const BoolNodeSchema = NodeBase.extend({
  kind: z.literal("bool"),
  value: z.boolean().nullable(),
  default: z.boolean().nullable(),
});

export const EnumNodeSchema = NodeBase.extend({
  kind: z.literal("enum"),
  value: z.unknown(),       // EnumNode.value is the enum member instance; opaque to client
  default: z.unknown(),
  enum_class_name: z.string(),
  choices: z.array(z.tuple([z.string(), z.unknown()])),  // [(name, member), ...]
});

export const LiteralNodeSchema = NodeBase.extend({
  kind: z.literal("literal"),
  value: z.unknown(),
  default: z.unknown(),
  choices: z.array(z.unknown()),
});

const FloatWireValueSchema = z.union([
  z.number(),
  z.enum(["NaN", "Infinity", "-Infinity"]),
]).nullable();

export const FloatNodeSchema = NodeBase.extend({
  kind: z.literal("float"),
  value: FloatWireValueSchema,
  default: FloatWireValueSchema,
  target_type_name: z.string(),
  ge: FloatWireValueSchema,
  le: FloatWireValueSchema,
  gt: FloatWireValueSchema,
  lt: FloatWireValueSchema,
  multiple_of: FloatWireValueSchema,
  allow_inf_nan: z.boolean(),
});

export const DecimalNodeSchema = NodeBase.extend({
  kind: z.literal("decimal"),
  // Decimal round-trips as a string via Pydantic JSON; preserves
  // precision (1e-30, etc.) that z.number() would lose.
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
  max_digits: z.number().nullable(),
  decimal_places: z.number().nullable(),
  ge: z.string().nullable(),
  le: z.string().nullable(),
  gt: z.string().nullable(),
  lt: z.string().nullable(),
  allow_inf_nan: z.boolean(),
});

export const DatetimeNodeSchema = NodeBase.extend({
  kind: z.literal("datetime"),
  // ISO 8601 datetime: "2025-01-15T10:30:00" or with tz "2025-01-15T10:30:00+00:00"
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
});

export const DateNodeSchema = NodeBase.extend({
  kind: z.literal("date"),
  // ISO 8601 date: "2025-01-15"
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
});

export const TimeNodeSchema = NodeBase.extend({
  kind: z.literal("time"),
  // ISO 8601 time: "14:30:00" or "14:30"
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
});

export const TimedeltaNodeSchema = NodeBase.extend({
  kind: z.literal("timedelta"),
  // ISO 8601 duration: "PT1H30M", "P1DT2H", etc.
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
});

export const IPAddressNodeSchema = NodeBase.extend({
  kind: z.literal("ip_address"),
  value: z.string().nullable(),
  default: z.string().nullable(),
  version: z.union([z.literal(4), z.literal(6)]),
  target_type_name: z.string().nullable(),
});

export const IPNetworkNodeSchema = NodeBase.extend({
  kind: z.literal("ip_network"),
  value: z.string().nullable(),
  default: z.string().nullable(),
  version: z.union([z.literal(4), z.literal(6)]),
  target_type_name: z.string().nullable(),
});

export const URLNodeSchema = NodeBase.extend({
  kind: z.literal("url"),
  value: z.string().nullable(),
  default: z.string().nullable(),
  // Fully qualified name of the URL type, e.g. "pydantic.HttpUrl".
  target_type_name: z.string(),
});

export const EmailNodeSchema = NodeBase.extend({
  kind: z.literal("email"),
  value: z.string().nullable(),
  default: z.string().nullable(),
});

export const PathNodeSchema = NodeBase.extend({
  kind: z.literal("path"),
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
});

export const UUIDNodeSchema = NodeBase.extend({
  kind: z.literal("uuid"),
  // Pydantic JSON-dumps UUID as string.
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
});

export const SecretNodeSchema = NodeBase.extend({
  kind: z.literal("secret"),
  // Hidden wire mode sends null value/default plus has_value. The optional
  // marker preserves compatibility with explicit legacy reveal mode, where
  // SecretStr is plaintext and SecretBytes is lossless hex.
  value: z.string().nullable(),
  default: z.string().nullable(),
  has_value: z.boolean().optional(),
  secret_kind: z.union([z.literal("str"), z.literal("bytes")]),
  target_type_name: z.string().nullable(),
});

export const PatternNodeSchema = NodeBase.extend({
  kind: z.literal("pattern"),
  // Regex source string (the pattern itself).
  value: z.string().nullable(),
  default: z.string().nullable(),
  // Python re flag bitmask; renderer derives single-char chips
  // (i/m/s/x/a/u) read-only for Phase 5 (no in-UI editing yet).
  flags: z.number(),
});

export const BytesNodeSchema = NodeBase.extend({
  kind: z.literal("bytes"),
  // BytesNode._serialize_value emits hex (lossless on round-trip).
  value: z.string().nullable(),
  default: z.string().nullable(),
  target_type_name: z.string(),
});

// GroupNode is recursive — define it before adding it to the union.
export interface GroupNodeData {
  kind: "group";
  name: string;
  description: string | null;
  required: boolean;
  error: string | null;
  schema_class: string;
  omitted: boolean;
  fields: FormNodeData[];
}

export const GroupNodeSchema: z.ZodType<GroupNodeData> = z.lazy(() =>
  NodeBase.extend({
    kind: z.literal("group"),
    schema_class: z.string(),
    omitted: z.boolean(),
    fields: z.array(FormNodeSchema),
  }),
);

// SequenceNode: list[T] / set[T] / tuple[T,...]. items is a recursive
// list of FormNodes (each item gets its own sub-tree).
export interface SequenceNodeData {
  kind: "sequence";
  name: string;
  description: string | null;
  required: boolean;
  error: string | null;
  omitted: boolean;
  origin: "list" | "set" | "tuple" | "tuple_fixed";
  items: FormNodeData[];
  item_type_name: string | null;        // null for tuple_fixed; FQ name otherwise
  slot_type_names: string[] | null;     // populated for tuple_fixed
  min_length: number | null;
  max_length: number | null;
}

export const SequenceNodeSchema: z.ZodType<SequenceNodeData> = z.lazy(() =>
  NodeBase.extend({
    kind: z.literal("sequence"),
    omitted: z.boolean(),
    origin: z.enum(["list", "set", "tuple", "tuple_fixed"]),
    items: z.array(FormNodeSchema),
    item_type_name: z.string().nullable(),
    slot_type_names: z.array(z.string()).nullable(),
    min_length: z.number().nullable(),
    max_length: z.number().nullable(),
  }),
);

// MappingNode: dict[K, V]. entries is a list of (key_node, value_node)
// tuples - 2-element arrays in JSON. Backend uses index-based removal
// and rename so the client doesn't have to worry about key uniqueness.
export interface MappingNodeData {
  kind: "mapping";
  name: string;
  description: string | null;
  required: boolean;
  error: string | null;
  omitted: boolean;
  entries: Array<[FormNodeData, FormNodeData]>;
  key_descriptor: FormNodeData | null;
  key_descriptor_error: string | null;
  key_type_name: string;
  value_type_name: string;
  min_length: number | null;
  max_length: number | null;
}

export const MappingNodeSchema: z.ZodType<MappingNodeData> = z.lazy(() =>
  NodeBase.extend({
    kind: z.literal("mapping"),
    omitted: z.boolean(),
    entries: z.array(z.tuple([FormNodeSchema, FormNodeSchema])),
    key_descriptor: FormNodeSchema.nullable(),
    key_descriptor_error: z.string().nullable(),
    key_type_name: z.string(),
    value_type_name: z.string(),
    min_length: z.number().nullable(),
    max_length: z.number().nullable(),
  }),
);

// UnionNode: T1 | T2 | ... (with optional discriminator). selected is the
// active variant node (matching one of variant_type_names). variant_index
// is the index into variant_type_names.
export interface UnionNodeData {
  kind: "union";
  name: string;
  description: string | null;
  required: boolean;
  error: string | null;
  variant_type_names: string[];
  selected_index: number | null;
  selected: FormNodeData | null;
}

export const UnionNodeSchema: z.ZodType<UnionNodeData> = z.lazy(() =>
  NodeBase.extend({
    kind: z.literal("union"),
    variant_type_names: z.array(z.string()),
    selected_index: z.number().nullable(),
    selected: FormNodeSchema.nullable(),
  }),
);

// AnyValueNode: typing.Any. mode auto-syncs to value's runtime shape
// (null/str/int/float/bool/list/dict). The wire value is the raw JSON.
export const AnyValueNodeSchema = NodeBase.extend({
  kind: z.literal("any"),
  mode: z.enum(["null", "str", "int", "float", "bool", "list", "dict"]),
  value: z.unknown(),
});

export const FormNodeSchema: z.ZodType<FormNodeData> = z.union([
  StringNodeSchema,
  IntNodeSchema,
  FloatNodeSchema,
  BoolNodeSchema,
  DecimalNodeSchema,
  DatetimeNodeSchema,
  DateNodeSchema,
  TimeNodeSchema,
  TimedeltaNodeSchema,
  IPAddressNodeSchema,
  IPNetworkNodeSchema,
  URLNodeSchema,
  EmailNodeSchema,
  PathNodeSchema,
  UUIDNodeSchema,
  SecretNodeSchema,
  PatternNodeSchema,
  BytesNodeSchema,
  EnumNodeSchema,
  LiteralNodeSchema,
  GroupNodeSchema,
  SequenceNodeSchema,
  MappingNodeSchema,
  UnionNodeSchema,
  AnyValueNodeSchema,
]);

export type FormNodeData =
  | z.infer<typeof StringNodeSchema>
  | z.infer<typeof IntNodeSchema>
  | z.infer<typeof FloatNodeSchema>
  | z.infer<typeof BoolNodeSchema>
  | z.infer<typeof DecimalNodeSchema>
  | z.infer<typeof DatetimeNodeSchema>
  | z.infer<typeof DateNodeSchema>
  | z.infer<typeof TimeNodeSchema>
  | z.infer<typeof TimedeltaNodeSchema>
  | z.infer<typeof IPAddressNodeSchema>
  | z.infer<typeof IPNetworkNodeSchema>
  | z.infer<typeof URLNodeSchema>
  | z.infer<typeof EmailNodeSchema>
  | z.infer<typeof PathNodeSchema>
  | z.infer<typeof UUIDNodeSchema>
  | z.infer<typeof SecretNodeSchema>
  | z.infer<typeof PatternNodeSchema>
  | z.infer<typeof BytesNodeSchema>
  | z.infer<typeof EnumNodeSchema>
  | z.infer<typeof LiteralNodeSchema>
  | GroupNodeData
  | SequenceNodeData
  | MappingNodeData
  | UnionNodeData
  | z.infer<typeof AnyValueNodeSchema>;

export const FormTreeSchema = z.object({
  schema_name: z.string(),
  root: GroupNodeSchema,
  variant: VariantStateSchema.nullable(),
  history: z.object({
    can_undo: z.boolean(),
    can_redo: z.boolean(),
  }),
  unsaved_count: z.number(),
  missing_required_paths: z.array(z.string()),
  preview: z.string(),
  readonly_paths: z.array(z.string()),
}).strict();

export type FormTree = z.infer<typeof FormTreeSchema>;
