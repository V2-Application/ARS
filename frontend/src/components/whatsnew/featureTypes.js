// New = it did not exist · Better = it works better than before · Fixed = it was wrong
export const TYPES = ['New', 'Better', 'Fixed']
export const TYPE_STYLE = {
  New: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  Better: 'bg-blue-50 text-blue-700 border-blue-200',
  Fixed: 'bg-amber-50 text-amber-800 border-amber-200',
}

/** Plain text for a mail or chat: [{ heading, items: [{ title, what, example }] }] */
export function shareText(title, groups, { examples = true } = {}) {
  const lines = [title]
  groups.forEach(g => {
    lines.push('', g.heading.toUpperCase())
    g.items.forEach(i => {
      lines.push(`• ${i.type ? `[${i.type}] ` : ''}${i.title}${i.what ? ` - ${i.what}` : ''}`)
      if (examples && i.example) lines.push(`   Example: ${i.example}`)
    })
  })
  return lines.join('\n')
}
