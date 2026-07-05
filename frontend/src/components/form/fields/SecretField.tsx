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
  const [local, setLocal] = useState<string>(node.value ?? "");
  const [error, setError] = useState<string | null>(node.error);
  const [revealed, setRevealed] = useState<boolean>(false);

  useEffect(() => {
    setLocal(node.value ?? "");
    setError(node.error);
  }, [node.value, node.error]);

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
          placeholder={isBytes ? "deadbeef (hex)" : undefined}
          value={local}
          onChange={(e) => {
            setLocal(e.target.value);
            clearFieldError(error, setError);
          }}
          onBlur={() => {
            if (local === (node.value ?? "")) return;
            let value = local;
            if (isBytes) {
              value = local.replace(/\s+/g, "");
              if (value !== "" && !HEX_RE.test(value)) {
                setError(`'${local}' is not valid hex`);
                return;
              }
              if (value.length % 2 !== 0) {
                setError(`hex must have an even number of digits (got ${value.length})`);
                return;
              }
            }
            mutation.mutate(
              { op: "set_value", path, value },
              {
                onError: (e) => {
                  setLocal(node.value ?? "");
                  setError(e instanceof Error ? e.message : String(e));
                },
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
      </div>
      <FieldError message={error} path={path} />
    </FieldRow>
  );
}
