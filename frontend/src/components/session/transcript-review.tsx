"use client";

import { useMemo, useState } from "react";
import { Users, Save, Sparkles, FileEdit } from "lucide-react";
import { apiFetch } from "@/lib/api";
import { SessionDetail } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";

interface Props {
  session: SessionDetail;
  onChanged: () => Promise<unknown>;
}

const SPEAKER_LABEL_RE = /\*\*(speaker_\d+):\*\*|^(speaker_\d+):/gm;

function detectSpeakers(transcription: string): string[] {
  const seen: string[] = [];
  for (const match of transcription.matchAll(SPEAKER_LABEL_RE)) {
    const label = match[1] || match[2];
    if (!seen.includes(label)) seen.push(label);
  }
  return seen;
}

export function TranscriptReview({ session, onChanged }: Props) {
  const [names, setNames] = useState<Record<string, string>>(session.speaker_map || {});
  const [savingNames, setSavingNames] = useState(false);
  const [regenerating, setRegenerating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editingTranscript, setEditingTranscript] = useState(false);
  const [transcriptDraft, setTranscriptDraft] = useState<string | null>(null);
  const [savingTranscript, setSavingTranscript] = useState(false);

  const speakers = useMemo(
    () => (session.transcription ? detectSpeakers(session.transcription) : []),
    [session.transcription],
  );

  async function handleSaveNames() {
    setSavingNames(true);
    setError(null);
    try {
      // Only send labels with a filled name
      const cleaned: Record<string, string> = {};
      for (const [k, v] of Object.entries(names)) {
        if (v && v.trim()) cleaned[k] = v.trim();
      }
      await apiFetch<SessionDetail>(`/sessions/${session.id}/speakers`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ speaker_map: cleaned }),
      });
      await onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro ao salvar nomes");
    } finally {
      setSavingNames(false);
    }
  }

  async function handleRegenerateSummary() {
    setRegenerating(true);
    setError(null);
    try {
      await apiFetch<SessionDetail>(`/sessions/${session.id}/summarize`, { method: "POST" });
      await onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro ao regerar o resumo");
    } finally {
      setRegenerating(false);
    }
  }

  async function handleSaveTranscript() {
    if (transcriptDraft === null) return;
    setSavingTranscript(true);
    setError(null);
    try {
      await apiFetch<SessionDetail>(`/sessions/${session.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ transcription: transcriptDraft }),
      });
      setEditingTranscript(false);
      setTranscriptDraft(null);
      await onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro ao salvar transcrição");
    } finally {
      setSavingTranscript(false);
    }
  }

  const hasUnsavedNames =
    JSON.stringify(names) !== JSON.stringify(session.speaker_map || {});

  return (
    <div className="mb-6">
      <h2 className="text-sm font-semibold text-muted-foreground mb-2">Revisar Transcrição</h2>

      {speakers.length > 0 ? (
        <div className="rounded-xl border border-border bg-card p-4 space-y-3">
          <div className="flex items-center gap-2 text-sm">
            <Users className="h-4 w-4 text-muted-foreground" />
            <span>
              Quem é quem? Os nomes substituem os rótulos na hora de gerar o resumo.
            </span>
          </div>
          <div className="space-y-2">
            {speakers.map((label) => (
              <div key={label} className="flex items-center gap-2">
                <span className="text-xs font-mono text-muted-foreground w-24 shrink-0">
                  {label}
                </span>
                <span className="text-muted-foreground">→</span>
                <input
                  value={names[label] || ""}
                  onChange={(e) => setNames({ ...names, [label]: e.target.value })}
                  placeholder="Nome do personagem/jogador"
                  className="flex-1 rounded-lg border border-border bg-background px-3 py-1.5 text-sm outline-none focus:ring-1 focus:ring-ring"
                />
              </div>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button size="sm" onClick={handleSaveNames} disabled={savingNames || !hasUnsavedNames}>
              {savingNames ? <Spinner className="h-4 w-4" /> : <Save className="h-4 w-4" />}
              Salvar Nomes
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={handleRegenerateSummary}
              disabled={regenerating}
              title="Gera um novo resumo aplicando os nomes salvos"
            >
              {regenerating ? <Spinner className="h-4 w-4" /> : <Sparkles className="h-4 w-4" />}
              Regerar Resumo com Nomes
            </Button>
          </div>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground mb-2">
          Transcrição de arquivo único — sem rótulos de falante para renomear.
        </p>
      )}

      {editingTranscript ? (
        <div className="mt-3 space-y-2">
          <Textarea
            value={transcriptDraft ?? session.transcription ?? ""}
            onChange={(e) => setTranscriptDraft(e.target.value)}
            rows={12}
            className="font-mono text-xs"
          />
          <div className="flex gap-2">
            <Button size="sm" onClick={handleSaveTranscript} disabled={savingTranscript}>
              {savingTranscript ? <Spinner className="h-4 w-4" /> : <Save className="h-4 w-4" />}
              Salvar Correções
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                setEditingTranscript(false);
                setTranscriptDraft(null);
              }}
            >
              Cancelar
            </Button>
          </div>
        </div>
      ) : (
        <Button
          size="sm"
          variant="ghost"
          className="mt-2"
          onClick={() => {
            setTranscriptDraft(null);
            setEditingTranscript(true);
          }}
        >
          <FileEdit className="h-4 w-4" />
          Editar texto da transcrição
        </Button>
      )}

      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}

      <div className="mt-3 rounded-xl border border-border bg-card p-4 text-sm whitespace-pre-wrap max-h-96 overflow-y-auto">
        {session.transcription}
      </div>
    </div>
  );
}
