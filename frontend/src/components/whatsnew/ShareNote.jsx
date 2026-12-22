import { useState } from 'react'
import { Copy, Download } from 'lucide-react'
import toast from 'react-hot-toast'
import Dialog from './Dialog'
import { shareText } from './featureTypes'

/** The features on the screen as plain text, to paste into a mail or chat. */
// access: export-open — everybody signed in may read What's New and pass it on
export default function ShareNote({ title, groups, fileName, onClose }) {
  const [examples, setExamples] = useState(true)
  const text = shareText(title, groups, { examples })
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); toast.success('Copied') }
    catch { toast.error('Not copied. Select the text and press Ctrl+C.') }
  }
  const download = () => {
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
    a.download = `${fileName}.txt`
    a.click()
    URL.revokeObjectURL(a.href)
  }
  return (
    <Dialog title="Share as text" width={760} onClose={onClose}
      foot={<>
        <label className="mr-auto flex items-center gap-2 text-xs text-gray-600 cursor-pointer">
          <input type="checkbox" checked={examples} onChange={e => setExamples(e.target.checked)} /> With examples
        </label>
        <button onClick={download} className="btn-secondary btn-sm"><Download size={14} /> Download</button>
        <button onClick={copy} className="btn-primary btn-sm"><Copy size={14} /> Copy</button>
      </>}>
      <textarea readOnly value={text} className="w-full h-[55vh] resize-none border border-gray-200 rounded-lg p-3 text-xs leading-relaxed text-gray-800 bg-gray-50" />
    </Dialog>
  )
}
