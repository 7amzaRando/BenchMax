import { Row, Section, inputCls } from './primitives'

export function ProviderSection({ providerUrl, onChange }: { providerUrl: string; onChange: (url: string) => void }) {
  return (
    <Section id="provider" title="Provider" desc="Default server address for fresh sessions. Changing it also updates the Connection tab right now.">
      <Row label="Default provider URL" hint="LM Studio, Ollama, or any OpenAI-compatible endpoint.">
        <input
          value={providerUrl}
          onChange={e => onChange(e.target.value)}
          className={`${inputCls} max-w-[420px] font-mono`} aria-label="Default provider URL"
        />
      </Row>
    </Section>
  )
}
