import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'

export interface DangerZoneProps {
  clearConfirm: string
  onClearConfirmChange: (value: string) => void
  onClear: () => void
}

/** Clear-all-history card (requires typing CONFIRM). */
export function DangerZone({ clearConfirm, onClearConfirmChange, onClear }: DangerZoneProps) {
  return (
    <Card>
      <CardHeader><CardTitle className="text-sm">Danger zone</CardTitle></CardHeader>
      <CardContent className="flex gap-2">
        <Input placeholder='Type "CONFIRM" to clear all history' value={clearConfirm} onChange={e=>onClearConfirmChange(e.target.value)} className="h-8 text-xs" />
        <Button variant="destructive" size="sm" onClick={onClear} disabled={clearConfirm!=='CONFIRM'}>Clear all</Button>
      </CardContent>
    </Card>
  )
}
