import { useEffect, useState } from "react";
import type { z } from "zod";

import { useApplyMutation } from "@/api/mutations";
import type { SecretNodeSchema } from "@/api/schemas";
import { Chip } from "@/components/form/chrome/Chip";
import { Description } from "@/components/form/chrome/Description";
import { FieldError, clearFieldError, fieldErrorControlProps } from "@/components/form/chrome/FieldError";
import { FieldHeader } from "@/components/form/chrome/FieldHeader";
import { FieldRow } from "@/components/form/chrome/FieldRow";
import { RequiredBadge } from "@/components/form/chrome/RequiredBadge";
import { TypeBadge } from "@/components/form/chrome/TypeBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type SecretNodeT = z.infer<typeof SecretNodeSchema>;

const HEX_RE = /^[0-9a-fA-F]*$/;

export function SecretField({ node, path }: { node: SecretNodeT; path: string }) {
  const mutation = useApplyMutation();
  const isBytes = node.secret_kind === "bytes";
  const hidden = node.has_value !== undefined;
  const configured = node.has_value ?? node.value !== null;
  const displayedValue = hidden ? "" : (node.value ?? "");
  const [local, setLocal] = useState<string>(displayedValue);
  const [error, setError] = useState<string | null>(node.error);
  const [revealed, setRevealed] = useState<boolean>(false);

  useEffect(() => {
    setLocal(hidden ? "" : (node.value ?? ""));
    setError(node.error);
  }, [hidden, node.value, node.has_value, node.error]);

  const rollback = (cause: unknown) => {
    setLocal(displayedValue);
    setError(cause instanceof Error ? cause.message : String(cause));
  };

  return (
    <FieldRow>
      <FieldHeader>
        <Label htmlFor={`field-${path}`} className="text-sm font-medium">
          {node.name}
        </Label>
        <TypeBadge node={node} />
        {node.required && <RequiredBadge />}
        <Chip>Secret{node.secret_kind === "bytes" ? "Bytes" : "Str"}</Chip>
        {isBytes && <Chip>hex</Chip>}
      </FieldHeader>
      {node.description && <Description>{node.description}</Description>}
      <div className="flex gap-2">
        <Input
          id={`field-${path}`}
          {...fieldErrorControlProps(error, path)}
          name={node.name}
          type={revealed ? "text" : "password"}
          className={isBytes ? "font-mono text-sm" : undefined}
          autoComplete="new-password"
          placeholder={hidden && configured ? "configured" : isBytes ? "deadbeef (hex)" : undefined}
          value={local}
          onChange={(e) => {
            setLocal(e.target.value);
            clearFieldError(error, setError);
          }}
          onBlur={(event) => {
            const target = event.relatedTarget as HTMLElement | null;
            if (target?.dataset.secretClear === path) return;
            let value = local;
            if (isBytes) {
              value = local.replace(/\s+/g, "");
              if (hidden && value === "") {
                setLocal("");
                return;
              }
              if (value !== "" && !HEX_RE.test(value)) {
                setError(`'${local}' is not valid hex`);
                return;
              }
              if (value.length % 2 !== 0) {
                setError(`hex must have an even number of digits (got ${value.length})`);
                return;
              }
            }
            if (hidden && value === "") return;
            if (!hidden && value === (node.value ?? "")) return;
            mutation.mutate(
              { op: "set_value", path, value },
              {
                onSuccess: () => {
                  if (hidden) setLocal("");
                },
                onError: rollback,
              },
            );
          }}
        />
        <Button
          type="button"
          variant="outline"
          size="sm"
          aria-label={revealed ? `hide ${node.name}` : `show ${node.name}`}
          aria-pressed={revealed}
          onClick={() => setRevealed((v) => !v)}
        >
          {revealed ? "hide" : "show"}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          aria-label={`clear ${node.name}`}
          data-secret-clear={path}
          disabled={!configured || mutation.isPending}
          onClick={() => {
            mutation.mutate(
              { op: "set_value", path, value: "" },
              {
                onSuccess: () => {
                  setLocal("");
                  setError(null);
                },
                onError: rollback,
              },
            );
          }}
        >
          clear
        </Button>
      </div>
      <FieldError message={error} path={path} />
    </FieldRow>
  );
}
