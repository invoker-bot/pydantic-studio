// Client-side unset detection for collapsed group summaries. Required-missing
// paths come from the server-authoritative FormTree.missing_required_paths
// value in the JSON API response.

import type {
  FormNodeData,
  GroupNodeData,
  MappingNodeData,
  SequenceNodeData,
  UnionNodeData,
} from "@/api/schemas";

export function isUnsetSubtree(node: FormNodeData): boolean {
  switch (node.kind) {
    case "group":
      return (
        (node as GroupNodeData).omitted ||
        (node as GroupNodeData).fields.every(isUnsetSubtree)
      );
    case "sequence":
      return (
        (node as SequenceNodeData).omitted ||
        (node as SequenceNodeData).items.length === 0
      );
    case "mapping":
      return (
        (node as MappingNodeData).omitted ||
        (node as MappingNodeData).entries.length === 0
      );
    case "union":
      return (node as UnionNodeData).selected == null;
    default:
      return (node as { value?: unknown }).value == null;
  }
}
