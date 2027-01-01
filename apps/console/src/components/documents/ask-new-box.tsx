'use client';

import * as React from 'react';
import { Sparkles } from 'lucide-react';

import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from '@/components/ui/input-group';

/** Asks for a new document in words; the chat it opens writes it. */
export function AskNewBox({ onAsk }: { onAsk: (words: string) => void }) {
  const [words, setWords] = React.useState('');
  return (
    <form
      className="w-full max-w-2xl"
      onSubmit={(e) => {
        e.preventDefault();
        if (words.trim()) onAsk(words.trim());
      }}
    >
      <InputGroup>
        <InputGroupAddon>
          <Sparkles aria-hidden />
        </InputGroupAddon>
        <InputGroupInput value={words} onChange={(e) => setWords(e.target.value)} aria-label="Describe what you need" placeholder="Describe what you need" data-testid="library-describe" />
        <InputGroupAddon align="inline-end">
          <InputGroupButton type="submit" variant="default" size="sm" disabled={!words.trim()} data-testid="library-describe-ask">
            Ask
          </InputGroupButton>
        </InputGroupAddon>
      </InputGroup>
    </form>
  );
}
