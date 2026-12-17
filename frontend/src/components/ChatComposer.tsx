import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ExternalLink, Loader2, MessageSquare, Reply, SendHorizontal, X } from 'lucide-react'
import { toast } from 'sonner'
import { EmoteButton, EmotePicker } from '@/components/ChatEmotes'
import { api, ApiError } from '@/lib/api'
import { choosePicks, chooseWheel, countUse, insertEmote, readUse, type PickEmote } from '@/lib/emotePicks'
import { loadPopularEmotes, type EmoteMap } from '@/lib/emotes'
import { PREF, readPref, writePref } from '@/lib/prefs'
import type { ChatConnectCode } from '@/lib/types'
import { cn } from '@/lib/utils'

/**
 * The bottom of the chat panel: saying something, or first connecting the
 * Twitch account to say it as. The account belongs to this device - everyone
 * shares FlinchTV's one login - and the server keeps its tokens.
 */

export interface ReplyTarget {
  id: string
  name: string
  text: string
}

// Twitch's own limit.
const MAX_LENGTH = 500
// Worth mentioning only once it is near.
const COUNT_FROM = 400

const ACCOUNT_KEY = ['chat-account']

export function useChatAccount() {
  return useQuery({ queryKey: ACCOUNT_KEY, queryFn: api.chatAccount, staleTime: 5 * 60_000 })
}

export function ChatComposer({
  login,
  emotes,
  serviceEmotes,
  reply,
  onReplyEnd,
  onConnected,
}: {
  login: string
  /** What works in this channel, besides Twitch's own. */
  emotes: EmoteMap
  /** Whether 7TV, BTTV and FFZ may be asked for any. */
  serviceEmotes: boolean
  reply: ReplyTarget | null
  onReplyEnd: () => void
  onConnected: (name: string) => void
}) {
  const queryClient = useQueryClient()
  const account = useChatAccount()
  const connect = useMutation({ mutationFn: api.chatConnect })
  const code = connect.data

  if (account.data?.login) {
    return (
      <MessageBox
        login={login}
        me={account.data.login}
        emotes={emotes}
        serviceEmotes={serviceEmotes}
        reply={reply}
        onReplyEnd={onReplyEnd}
      />
    )
  }
  // Nothing to connect with, or no telling: Twitch's own page always works.
  if (!account.data?.available) {
    return (
      <a
        href={popoutUrl(login)}
        target="_blank"
        rel="noreferrer"
        className="flex h-11 items-center justify-between gap-2 rounded-(--r-control) border border-white/14 bg-white/7 px-4 text-sm text-ink-300 transition-colors hover:bg-white/12 hover:text-white"
      >
        Send a message on Twitch
        <ExternalLink className="size-4 shrink-0" aria-hidden />
      </a>
    )
  }
  if (code) {
    return (
      <ApproveCode
        key={code.user_code}
        code={code}
        onConnected={async () => {
          const fresh = await queryClient.fetchQuery({ queryKey: ACCOUNT_KEY, queryFn: api.chatAccount, staleTime: 0, retry: 5 })
          connect.reset()
          if (fresh.login) onConnected(fresh.login)
        }}
        onNewCode={() => connect.mutate()}
        onCancel={() => connect.reset()}
      />
    )
  }
  return (
    <div className="space-y-1.5">
      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => connect.mutate()}
          disabled={connect.isPending}
          className="flex h-11 min-w-0 flex-1 items-center justify-center gap-2 rounded-(--r-control) bg-twitch-600 px-4 text-sm font-semibold text-white transition-colors hover:bg-[#7a35ee] disabled:opacity-70"
        >
          {connect.isPending ? (
            <Loader2 className="size-4 shrink-0 animate-spin" aria-hidden />
          ) : (
            <MessageSquare className="size-4 shrink-0" aria-hidden />
          )}
          <span className="truncate">Connect Twitch to chat</span>
        </button>
        <a
          href={popoutUrl(login)}
          target="_blank"
          rel="noreferrer"
          aria-label="Open this chat on Twitch"
          title="Open this chat on Twitch"
          className="grid size-11 shrink-0 place-items-center rounded-(--r-control) border border-white/14 bg-white/7 text-ink-300 transition-colors hover:bg-white/12 hover:text-white"
        >
          <ExternalLink className="size-4" aria-hidden />
        </a>
      </div>
      {connect.error && <Problem>{connect.error.message}</Problem>}
    </div>
  )
}

function popoutUrl(login: string): string {
  return `https://www.twitch.tv/popout/${encodeURIComponent(login)}/chat?popout=`
}

function Problem({ children }: { children: string }) {
  return (
    <p role="alert" className="px-1 text-xs leading-4 text-amber-200">
      {children}
    </p>
  )
}

/* -------------------------------------------------------------- connecting */

function ApproveCode({
  code,
  onConnected,
  onNewCode,
  onCancel,
}: {
  code: ChatConnectCode
  onConnected: () => void
  onNewCode: () => void
  onCancel: () => void
}) {
  const poll = useQuery({
    queryKey: ['chat-connect', code.user_code],
    queryFn: api.chatConnectPoll,
    // Twitch says how often it may be asked; a moment more keeps clear of it.
    refetchInterval: (query) =>
      query.state.error instanceof ApiError || (query.state.data && query.state.data.status !== 'pending')
        ? false
        : code.interval * 1000 + 250,
    // Approving happens in another tab, with this one in the background.
    refetchIntervalInBackground: true,
    retry: false,
    gcTime: 0,
  })
  const status = poll.data?.status
  const done = useRef(onConnected)
  done.current = onConnected
  useEffect(() => {
    if (status === 'connected') done.current()
  }, [status])

  // Only an answer ends it. A request that never got one is what an iPad makes
  // of this page while Twitch is in front, and the next one will do.
  const refused = poll.error instanceof ApiError ? poll.error.message : null
  const over = status === 'expired' || refused !== null
  return (
    <section
      aria-label="Connect Twitch"
      className="space-y-3 rounded-2xl border border-white/14 bg-white/7 p-4 text-sm text-ink-200"
    >
      <div className="flex items-start justify-between gap-2">
        <p className="font-semibold text-white">{over ? 'Not connected' : 'Approve FlinchTV on Twitch'}</p>
        <button
          type="button"
          onClick={onCancel}
          aria-label="Cancel"
          className="-m-1.5 grid size-8 shrink-0 place-items-center rounded-full text-ink-300 hover:bg-white/10 hover:text-white"
        >
          <X className="size-4" />
        </button>
      </div>
      {over ? (
        <>
          <p className="text-xs leading-4 text-ink-300">
            {refused ?? 'The code ran out or was turned down on Twitch.'}
          </p>
          <button
            type="button"
            onClick={onNewCode}
            className="h-10 w-full rounded-(--r-control) bg-twitch-600 text-sm font-semibold text-white hover:bg-[#7a35ee]"
          >
            Get a new code
          </button>
        </>
      ) : (
        <>
          <p className="rounded-xl bg-black/30 py-2 text-center font-mono text-xl font-semibold tracking-[0.2em] text-white">
            {code.user_code}
          </p>
          <a
            href={code.verification_uri}
            target="_blank"
            rel="noreferrer"
            className="flex h-10 items-center justify-center gap-2 rounded-(--r-control) bg-twitch-600 text-sm font-semibold text-white hover:bg-[#7a35ee]"
          >
            Open Twitch
            <ExternalLink className="size-4" aria-hidden />
          </a>
          <p className="text-xs leading-4 text-ink-400">
            Or enter the code at twitch.tv/activate on any device. FlinchTV may then send chat messages as you from this
            device, and nothing else.
          </p>
          <p role="status" className="flex items-center gap-1.5 text-xs text-ink-300">
            <Loader2 className="size-3.5 animate-spin" aria-hidden />
            Waiting for Twitch…
          </p>
        </>
      )}
    </section>
  )
}

/** For the chat options: who this device writes as, and the way out. */
export function DisconnectChat({ login }: { login: string }) {
  const queryClient = useQueryClient()
  const disconnect = useMutation({
    mutationFn: api.chatDisconnect,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ACCOUNT_KEY }),
    onError: (error) => toast.error(error.message),
  })
  return (
    <div className="flex items-center justify-between gap-3 py-1 text-sm">
      <span className="min-w-0 truncate text-ink-200">
        Chatting as <span className="font-semibold text-white">{login}</span>
      </span>
      <button
        type="button"
        onClick={() => disconnect.mutate()}
        disabled={disconnect.isPending}
        className="shrink-0 text-xs font-medium text-twitch-400 hover:text-white hover:underline disabled:opacity-60"
      >
        Disconnect
      </button>
    </div>
  )
}

/* ----------------------------------------------------------------- writing */

const NONE: PickEmote[] = []

function MessageBox({
  login,
  me,
  emotes,
  serviceEmotes,
  reply,
  onReplyEnd,
}: {
  login: string
  me: string
  emotes: EmoteMap
  serviceEmotes: boolean
  reply: ReplyTarget | null
  onReplyEnd: () => void
}) {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState('')
  const [problem, setProblem] = useState<string | null>(null)
  const box = useRef<HTMLTextAreaElement>(null)
  const [picking, setPicking] = useState(false)
  const [use, setUse] = useState(readUse)
  const caret = useRef<number | null>(null)

  useEffect(() => {
    if (reply) box.current?.focus()
  }, [reply])

  const popular = useQuery({
    queryKey: ['popular-emotes'],
    queryFn: loadPopularEmotes,
    enabled: serviceEmotes,
    staleTime: 24 * 60 * 60_000,
    gcTime: Infinity,
    retry: 1,
  })
  const popularEmotes = (serviceEmotes && popular.data) || NONE
  const picks = useMemo(() => choosePicks(use, popularEmotes, emotes), [use, popularEmotes, emotes])

  const wheelEmotes = () => {
    const wheel = chooseWheel(picks, emotes, readPref<string[]>(PREF.chatWheel, []))
    writePref(PREF.chatWheel, wheel.map((emote) => emote.name))
    return wheel
  }

  const pick = useCallback((name: string, touch: boolean) => {
    const element = box.current
    if (!element) return
    const next = insertEmote(element.value, element.selectionStart, element.selectionEnd, name)
    if (next.text.length > MAX_LENGTH) return
    setDraft(next.text)
    setProblem(null)
    // A finger that was not typing did not ask for the keyboard.
    if (!touch) element.focus()
    caret.current = next.caret
  }, [])
  const stopPicking = useCallback(() => {
    setPicking(false)
    box.current?.focus()
  }, [])

  // React puts the cursor at the end when it changes the text.
  useLayoutEffect(() => {
    const at = caret.current
    caret.current = null
    if (at !== null && document.activeElement === box.current) box.current?.setSelectionRange(at, at)
  }, [draft])

  const send = useMutation({
    mutationFn: (message: { text: string; replyTo?: string }) =>
      api.sendChat({ channel: login, text: message.text, reply_to: message.replyTo }),
  })

  const submit = () => {
    const text = draft.trim()
    if (!text) return
    // Cleared at once, as in any chat, and handed back if it did not go. The
    // message itself turns up in the list when Twitch sends it to everyone.
    setDraft('')
    setProblem(null)
    setPicking(false)
    onReplyEnd()
    const failed = (why: string) => {
      setProblem(why)
      setDraft((current) => current || text)
    }
    send.mutate(
      { text, replyTo: reply?.id },
      {
        onSuccess: (result) => {
          if (result.sent) setUse((current) => countUse(current, text, emotes))
          else failed(result.reason ?? 'Twitch did not post the message.')
        },
        onError: (error) => {
          failed(error instanceof ApiError ? error.message : 'No connection. Your message was kept.')
          // No longer connected: go back to offering it.
          if (error instanceof ApiError && error.status === 409) {
            toast.error(error.message)
            void queryClient.invalidateQueries({ queryKey: ACCOUNT_KEY })
          }
        },
      },
    )
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault()
        submit()
      }}
      className="space-y-1.5"
    >
      {picking && (
        <EmotePicker picks={picks} serviceEmotes={serviceEmotes} onPick={pick} onClose={stopPicking} />
      )}
      {reply && (
        <div className="flex items-center gap-2 rounded-xl bg-white/7 py-1 pr-1 pl-3 text-xs text-ink-300">
          <Reply className="size-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 flex-1 truncate">
            Replying to <span className="font-semibold text-white">{reply.name}</span>: {reply.text}
          </span>
          <button
            type="button"
            onClick={onReplyEnd}
            aria-label="Cancel reply"
            className="grid size-7 shrink-0 place-items-center rounded-full hover:bg-white/10 hover:text-white"
          >
            <X className="size-3.5" />
          </button>
        </div>
      )}
      <div className="flex items-end gap-1 rounded-[1.4rem] border border-white/14 bg-white/7 p-1 pl-4 transition-colors focus-within:border-twitch-500/70 simple:rounded-xl">
        <textarea
          ref={box}
          rows={1}
          value={draft}
          maxLength={MAX_LENGTH}
          onChange={(event) => {
            // One line, however it was pasted: Twitch has no line breaks.
            setDraft(event.target.value.replace(/\s*[\r\n]+\s*/g, ' '))
            setProblem(null)
          }}
          onKeyDown={(event) => {
            if (event.key === 'Escape' && reply) onReplyEnd()
            // While composing (Japanese, Chinese...), Enter picks the word.
            if (event.key !== 'Enter' || event.nativeEvent.isComposing) return
            event.preventDefault()
            submit()
          }}
          aria-label={`Message as ${me}`}
          placeholder={`Message as ${me}`}
          enterKeyHint="send"
          autoComplete="off"
          // Below 16px, an iPad zooms the whole page in on focus.
          className="field-sizing-content max-h-28 min-h-9 min-w-0 flex-1 resize-none bg-transparent py-2 text-sm leading-5 text-white outline-none placeholder:truncate placeholder:text-ink-400 focus-visible:ring-0 focus-visible:ring-offset-0 pointer-coarse:text-base"
        />
        <EmoteButton
          open={picking}
          onToggle={() => setPicking((open) => !open)}
          wheelEmotes={wheelEmotes}
          onPick={pick}
        />
        <button
          type="submit"
          aria-label="Send"
          title="Send"
          disabled={!draft.trim()}
          // Keeps the keyboard up on a touch screen between messages.
          onPointerDown={(event) => event.preventDefault()}
          className="grid size-9 shrink-0 place-items-center rounded-full bg-twitch-600 text-white transition-colors hover:bg-[#7a35ee] disabled:bg-transparent disabled:text-ink-400"
        >
          <SendHorizontal className="size-4" aria-hidden />
        </button>
      </div>
      {problem && <Problem>{problem}</Problem>}
      {draft.length >= COUNT_FROM && (
        <p className={cn('px-1 text-right text-xs tabular-nums', draft.length >= MAX_LENGTH ? 'text-amber-200' : 'text-ink-400')}>
          {draft.length} / {MAX_LENGTH}
        </p>
      )}
    </form>
  )
}
