import type { TurnMessage } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ConversationViewer, TurnCharts } from '@/components/TurnCharts'

export interface ConversationState {
  turns: TurnMessage[]
  assistantTurns: TurnMessage[]
  parseError: boolean
}

export interface ConversationPanelProps {
  conversation: ConversationState | null
  selectedTask: string
  showConversation: boolean
  onToggle: () => void
}

/** Malformed-turn alert, conversation viewer toggle and per-turn charts. */
export function ConversationPanel({ conversation, selectedTask, showConversation, onToggle }: ConversationPanelProps) {
  return (
    <>
      {conversation?.parseError && (
        <div role="alert" className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-800 dark:text-amber-300">
          Conversation data for “{selectedTask}” could not be read — showing no turns.
        </div>
      )}
      {conversation && conversation.turns.length > 0 && (
        <div className="space-y-3">
          <Button variant="outline" size="sm" onClick={onToggle}>{showConversation ? 'Hide conversation' : `View conversation (${conversation.turns.length} msgs · ${conversation.assistantTurns.length} turns)`}</Button>
          {showConversation && <Card><CardHeader><CardTitle className="text-sm">Conversation — {selectedTask}</CardTitle></CardHeader><CardContent><ConversationViewer turns={conversation.turns} /></CardContent></Card>}
          <TurnCharts turns={conversation.turns} />
        </div>
      )}
    </>
  )
}
