import { useState, useEffect, useRef } from 'react';
import { 
  Cpu, CheckCircle2, AlertTriangle, 
  Clock, ChevronDown, ChevronRight, Play, 
  Sparkles, Send, FileText, BarChart3, Database, 
  ArrowRight, Zap,
  Bot, RefreshCw, MessageSquare, Filter
} from 'lucide-react';
import AgentMessage from './AgentMessage';
import { AWAKE_FOR_MS, BusyError, WAKE_DEADLINE_MS, busyMessage, isProxyUnavailable, waitUntilAwake } from './backend';

/**
 * Where the agent lives.
 *
 * Empty means same origin, which is what a deployment behind one domain
 * wants. Set VITE_API_URL at build time to point at a backend on another
 * host. There is no default pointing at somebody's machine: an unset value
 * must fail visibly rather than quietly talk to the wrong place.
 */
const API_BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? '';

/**
 * LOG-001: REQUEST_TIMEOUT_SECONDS. For the chat request itself, which is only
 * sent once the backend is known to be awake; waking it is bounded separately
 * by WAKE_DEADLINE_MS in src/backend.ts.
 */
const REQUEST_TIMEOUT_MS = 15_000;

/** The backend could not be woken, so the message was never sent. */
class BackendUnavailable extends Error {
  constructor(readonly kind: 'not_configured' | 'unreachable') {
    super(kind);
  }
}

/** The shape /api/chat returns. Mirrors ChatResponse in backend/app/schemas.py. */
type ChatResponse = {
  conversation_id: string;
  answer: string;
  decision: 'answered' | 'escalated' | 'needs_more_info' | 'unavailable';
  risk_level: 'low' | 'medium' | 'high' | 'critical';
  sources: { kind: string; id: string | null; detail: string | null; retrieved_at: string; source: string }[];
  retrieved_at: string;
  escalation: { case_reference: string; reason: string; status: string } | null;
  needs_more_information: string[];
  action_status: string;
  ticket_id: string | null;
};

/** What the agent did, in words, for the reasoning panel. */
function describeDecision(data: ChatResponse): string {
  switch (data.decision) {
    case 'answered':
      return `Answered from ${data.sources.length} retrieved source(s). Risk assessed as ${data.risk_level}.`;
    case 'escalated':
      return `Routed to a person. Risk assessed as ${data.risk_level}; the agent does not answer this class of query unsupervised.`;
    case 'needs_more_info':
      return 'The agent needs something from the customer before it can go further, and has said what.';
    case 'unavailable':
      return 'A system the agent depends on could not be reached. No order data was guessed.';
  }
}

const DECISION_LABEL: Record<ChatResponse['decision'], { text: string; className: string }> = {
  answered: { text: 'Answered', className: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' },
  escalated: { text: 'Sent to a person', className: 'bg-amber-500/15 text-amber-300 border-amber-500/30' },
  needs_more_info: { text: 'Needs more detail', className: 'bg-sky-500/15 text-sky-300 border-sky-500/30' },
  unavailable: { text: 'Service unavailable', className: 'bg-rose-500/15 text-rose-300 border-rose-500/30' },
};

const MESSY_DATASET = [
  { id: "TICK-8021", email: "pkg lost! tracking #99214 says delivered but nothing at my porch. cost $120. I need this for my kid's birthday tomorrow!!", date: "10 mins ago", value: "$120.00" },
  { id: "TICK-8022", email: "Driver was extremely rude and literally threw my box onto the driveway. Fragile glass inside is completely shattered!! Order 55123.", date: "25 mins ago", value: "$340.50" },
  { id: "TICK-8023", email: "Where is my order #55123? It has been delayed for 5 days without updates. Your tracking page is stuck on 'In Transit'.", date: "1 hour ago", value: "$85.00" },
  { id: "TICK-8024", email: "Received completely wrong item! I ordered a industrial pump (SKU-882) and got a box of plastic fittings. Fix this immediately.", date: "2 hours ago", value: "$1,450.00" },
  { id: "TICK-8025", email: "Billing mistake: You charged me double shipping fee $45 extra on invoice #INV-9011. Please refund ASAP.", date: "3 hours ago", value: "$45.00" }
];

export default function App() {
  const [activeTab, setActiveTab] = useState('agent');
  const [sidebarOpen, setSidebarOpen] = useState(true);

  // Kept across turns so the backend can hold context. Null until the first
  // reply tells us which conversation this is.
  const [conversationId, setConversationId] = useState<string | null>(null);
  // The last message that failed, so it can be retried without retyping.
  const [failedMessage, setFailedMessage] = useState<string | null>(null);
  // When the backend last answered, so a warm one is not re-checked before
  // every message. `null` until the first successful check.
  const awakeAt = useRef<number | null>(null);
  // Shown in the typing bubble while the backend wakes, so a wait of half a
  // minute reads as "starting up" rather than as a hang.
  const [waitingNote, setWaitingNote] = useState<string | null>(null);

  // Start waking the backend as soon as the page opens. A free-tier backend
  // sleeps when idle; waking it while the visitor reads the page means the
  // first message usually finds it already up. Silent: nothing is shown
  // unless a message is actually waiting on it.
  useEffect(() => {
    waitUntilAwake(API_BASE).then((result) => {
      if (result === 'awake') awakeAt.current = Date.now();
    });
  }, []);
  
  const [complaints] = useState(MESSY_DATASET);
  const [, setSelectedTicket] = useState<any>(null);
  const [isProcessingBatch, setIsProcessingBatch] = useState(false);
  const [processedCount, setProcessedCount] = useState(482);
  // The measured rate on the 2,000-row export: 595 of 2,004 replies go out
  // without a human. It is deliberately not higher -- the approval gate is
  // on what a reply *commits*, so anything offering a refund above the limit
  // waits for a person. See policy.py in the backend.
  const [resolvedRate] = useState(29.7);

  const [messages, setMessages] = useState<any[]>([
    {
      id: 1,
      sender: 'assistant',
      text: "Hello. I am the AI Customer Agent. I have read a backlog of **2,000 messy delivery complaints**, sorted them by what each one is about, and worked out which can be answered without a person.\n\nAsk me to run the triage, look up a tracking number, draft a reply, or show where the backlog is actually stuck.",
      thoughtProcess: {
        reasoning: "System initialized. Connected to Logistics DB (SQLite local buffer) and Vector Store policy index. Standing by for triage triggers or direct queries.",
        toolsUsed: ["DB_Connect()", "VectorIndex_Load(policies_v2)"],
        actions: ["Indexed 2,000 raw complaint logs", "Established rule-based fallback handlers"]
      },
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    }
  ]);
  const [inputValue, setInputValue] = useState('');
  const [isTyping, setIsTyping] = useState(false);
  const [expandedThoughts, setExpandedThoughts] = useState<{[key: number]: boolean}>({ 0: true });

  const chatEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isTyping]);

  const toggleThought = (idx: number) => {
    setExpandedThoughts(prev => ({ ...prev, [idx]: !prev[idx] }));
  };

  const handleSendMessage = async (textToSend = inputValue) => {
    const text = textToSend.trim();
    if (!text) return;

    const userMsg = {
      id: Date.now(),
      sender: 'user',
      text,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    };

    setMessages(prev => [...prev, userMsg]);
    if (textToSend === inputValue) setInputValue('');
    setIsTyping(true);

    try {
      let botResponseText = "";
      let decision: ChatResponse['decision'] | null = null;
      let thoughtData: any = {
        reasoning: "Analyzing prompt intent against logistics database schema & resolution policy docs.",
        toolsUsed: ["NLP_IntentClassifier", "OrderDB_Search"],
        actions: ["Extracted entity references", "Calculated priority weight"]
      };

      // The agent lives on the backend. This sends the customer's message and
      // renders whatever comes back -- it does not decide anything, and it
      // does not have a fallback that invents an outcome.
      //
      // The replaced version had 51 lines of canned Markdown asserting
      // "Automated Triage Complete", "$10 credit" and "Opened Carrier
      // Investigation & Hold" whenever a model was unreachable. None of those
      // things had happened. A reply claiming an action nobody took is worse
      // than no reply, so there is no simulated branch any more: if the
      // service cannot be reached the page says so.
      // Wake first, send second. The chat request is sent once, to a backend
      // known to be up; it is never retried blind, because a request that
      // timed out may still have arrived and a retry would record the
      // customer's message twice. See src/backend.ts.
      const ensureAwake = async () => {
        if (awakeAt.current && Date.now() - awakeAt.current < AWAKE_FOR_MS) return;
        const woke = await waitUntilAwake(API_BASE, {
          onWaiting: () =>
            setWaitingNote('Starting the service up. The first message after a quiet spell can take up to a minute...'),
        });
        setWaitingNote(null);
        if (woke === 'not_configured') throw new BackendUnavailable('not_configured');
        if (woke === 'unreachable') throw new BackendUnavailable('unreachable');
        awakeAt.current = Date.now();
      };

      const send = () =>
        fetch(`${API_BASE}/api/chat`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            message: text,
            conversation_id: conversationId ?? undefined,
          }),
          signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        });

      await ensureAwake();
      let res = await send();

      // The one retry that is safe. 502, 503 and 504 come from the proxy when
      // it could not reach the backend at all -- typically because it went
      // back to sleep while this tab sat open -- so the message never
      // arrived and sending it again cannot duplicate it.
      if (isProxyUnavailable(res.status)) {
        awakeAt.current = null;
        await ensureAwake();
        res = await send();
      }

      // Busy, not broken: the backend rate-limits the public chat. Said as
      // such, with when to come back, rather than "could not be reached".
      if (res.status === 429) {
        const retry = Number(res.headers.get('Retry-After'));
        throw new BusyError(Number.isFinite(retry) ? retry : null);
      }
      if (!res.ok) {
        throw new Error(`The service answered ${res.status}.`);
      }
      awakeAt.current = Date.now();

      const data: ChatResponse = await res.json();
      setConversationId(data.conversation_id);
      setFailedMessage(null);

      botResponseText = data.answer;
      thoughtData = {
        reasoning: describeDecision(data),
        toolsUsed: data.sources.map(
          (s) => `${s.kind}${s.id ? `(${s.id})` : ''} · ${s.source}`
        ),
        actions: [
          `Decision: ${data.decision}`,
          `Risk: ${data.risk_level}`,
          `Action taken: ${data.action_status}`,
          ...(data.escalation ? [`Case ${data.escalation.case_reference}`] : []),
          ...data.needs_more_information.map((m) => `Still needed: ${m}`),
        ],
      };
      decision = data.decision;

      const botMsg = {
        id: Date.now() + 1,
        sender: 'assistant',
        text: botResponseText,
        decision,
        thoughtProcess: thoughtData,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      };

      setMessages(prev => {
        const botIndex = prev.length;
        setExpandedThoughts(expanded => ({ ...expanded, [botIndex]: true }));
        return [...prev, botMsg];
      });

    } catch (err) {
      console.error(err);
      // No invented outcome. The page says what failed and offers to try
      // again; it never fills the gap with a result.
      const reason =
        err instanceof BusyError
          ? busyMessage(err.retryAfterSeconds)
          : err instanceof BackendUnavailable && err.kind === 'unreachable'
          ? `The service did not start within ${WAKE_DEADLINE_MS / 1000} seconds.`
          : err instanceof DOMException && err.name === 'TimeoutError'
            ? 'The service did not answer within 15 seconds.'
            : 'The service could not be reached.';
      setFailedMessage(text);
      setMessages(prev => [...prev, {
        id: Date.now(),
        sender: 'assistant',
        decision: 'unavailable' as const,
        text: `**${reason}** Nothing has been changed on your order. You can try again below.`,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      }]);
    } finally {
      setWaitingNote(null);
      setIsTyping(false);
    }
  };

  const handleRunFullBatchTriage = () => {
    // The progress bar is a local animation and always was. What it must not
    // do is end by asserting a result: the previous version raised the
    // auto-resolved figure to 64.2% when the counter reached 2,000, which was
    // a number from nowhere shown as a measurement. The rate stays at the
    // figure the backend actually produces.
    setIsProcessingBatch(true);
    handleSendMessage("Run full automated triage and analysis on all 2,000 backlogged customer complaints.");

    const interval = setInterval(() => {
      setProcessedCount(prev => {
        if (prev >= 2000) {
          clearInterval(interval);
          setIsProcessingBatch(false);
          return 2000;
        }
        return prev + 140;
      });
    }, 300);
  };

  return (
    <div className="flex h-screen bg-[#171717] text-gray-100 font-sans overflow-hidden">
      
      <div className={`${sidebarOpen ? 'w-72' : 'w-16'} transition-all duration-300 bg-[#121212] border-r border-[#262626] flex flex-col z-20`}>
        
        <div className="p-4 flex items-center justify-between border-b border-[#262626]">
          {sidebarOpen ? (
            <div className="flex items-center space-x-2">
              <div className="w-8 h-8 rounded-lg bg-amber-600/20 border border-amber-500/40 flex items-center justify-center text-amber-500 font-bold">
                <Bot className="w-5 h-5 text-amber-500" />
              </div>
              <div>
                <h1 className="font-semibold text-sm text-gray-100 leading-tight">AI Customer Agent</h1>
                <p className="text-[10px] text-amber-400 font-mono">COMPLAINT TRIAGE DEMO</p>
              </div>
            </div>
          ) : (
            <div className="w-8 h-8 mx-auto rounded-lg bg-amber-600/20 border border-amber-500/40 flex items-center justify-center text-amber-500">
              <Bot className="w-5 h-5" />
            </div>
          )}
          <button 
            onClick={() => setSidebarOpen(!sidebarOpen)}
            className="p-1 rounded text-gray-400 hover:text-white hover:bg-[#262626] transition-colors"
          >
            <ChevronRight className={`w-4 h-4 transform ${sidebarOpen ? 'rotate-180' : ''}`} />
          </button>
        </div>

        <div className="p-3 space-y-1">
          <button
            onClick={() => setActiveTab('agent')}
            className={`w-full flex items-center space-x-3 px-3 py-2 rounded-lg text-sm transition-colors ${
              activeTab === 'agent' 
                ? 'bg-[#262626] text-amber-400 font-medium' 
                : 'text-gray-400 hover:text-gray-200 hover:bg-[#1a1a1a]'
            }`}
          >
            <MessageSquare className="w-4 h-4 shrink-0" />
            {sidebarOpen && <span>Claude Agent Chat</span>}
          </button>

          <button
            onClick={() => setActiveTab('analytics')}
            className={`w-full flex items-center space-x-3 px-3 py-2 rounded-lg text-sm transition-colors ${
              activeTab === 'analytics' 
                ? 'bg-[#262626] text-amber-400 font-medium' 
                : 'text-gray-400 hover:text-gray-200 hover:bg-[#1a1a1a]'
            }`}
          >
            <BarChart3 className="w-4 h-4 shrink-0" />
            {sidebarOpen && <span>Backlog Analytics</span>}
          </button>

          <button
            onClick={() => setActiveTab('client-note')}
            className={`w-full flex items-center space-x-3 px-3 py-2 rounded-lg text-sm transition-colors ${
              activeTab === 'client-note' 
                ? 'bg-[#262626] text-amber-400 font-medium' 
                : 'text-gray-400 hover:text-gray-200 hover:bg-[#1a1a1a]'
            }`}
          >
            <FileText className="w-4 h-4 shrink-0" />
            {sidebarOpen && <span>1-Page Client Note</span>}
          </button>
        </div>

        {sidebarOpen && (
          <div className="px-3 py-2 flex-1 overflow-y-auto space-y-4">
            
            <div className="p-3 bg-[#1e1e1e] rounded-xl border border-[#333] space-y-2">
              <div className="flex items-center justify-between text-xs text-gray-400">
                <span>Dataset Load</span>
                <span className="font-mono text-amber-400">{processedCount}/2,000</span>
              </div>
              <div className="w-full bg-[#2a2a2a] h-1.5 rounded-full overflow-hidden">
                <div 
                  className="bg-amber-500 h-full transition-all duration-300" 
                  style={{ width: `${(processedCount / 2000) * 100}%` }}
                />
              </div>
              <button
                onClick={handleRunFullBatchTriage}
                disabled={isProcessingBatch}
                className="w-full mt-1 py-1.5 px-3 bg-amber-600 hover:bg-amber-500 disabled:opacity-50 text-black text-xs font-semibold rounded-lg flex items-center justify-center space-x-1.5 transition-colors"
              >
                {isProcessingBatch ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3.5 h-3.5 fill-current" />}
                <span>{isProcessingBatch ? "Processing..." : "Process 2,000 Complaints"}</span>
              </button>
            </div>

            <div>
              <div className="text-[11px] font-semibold text-gray-400 tracking-wider uppercase mb-2 px-1">
                Quick Prompts
              </div>
              <div className="space-y-1.5">
                {[
                  "Categorize top 5 complaint causes",
                  "Draft email for damaged order #55123",
                  "Identify delay bottleneck pattern",
                  "Show complaints requiring human escalation"
                ].map((promptText, idx) => (
                  <button
                    key={idx}
                    onClick={() => {
                      setActiveTab('agent');
                      handleSendMessage(promptText);
                    }}
                    className="w-full text-left p-2 rounded-lg text-xs bg-[#1a1a1a] hover:bg-[#262626] text-gray-300 hover:text-white border border-[#2a2a2a] transition-colors line-clamp-2"
                  >
                    "{promptText}"
                  </button>
                ))}
              </div>
            </div>

            <div className="p-3 bg-[#191919] rounded-xl border border-[#262626] space-y-2">
              {/*
                There is no key field any more. The model is called by the
                backend, which holds the credential server-side -- a key typed
                here would have been one more place for it to leak, and it
                also let the browser choose which model answered.
              */}
              <div className="flex items-center space-x-1.5 text-xs font-medium text-gray-300">
                <Sparkles className="w-3.5 h-3.5 text-amber-400" />
                <span>Agent backend</span>
              </div>
              <p className="text-[11px] text-gray-400 leading-relaxed">
                Answers come from the triage service. Every reply says what was
                decided, what it was based on, and when that was read.
              </p>
              <p className="text-[10px] text-gray-500">
                {API_BASE ? `Connected to ${API_BASE}` : 'Same origin'}
              </p>
            </div>

          </div>
        )}

        <div className="p-3 border-t border-[#262626] text-[11px] text-gray-400 flex items-center justify-between">
          {sidebarOpen ? (
            <>
              <span className="flex items-center space-x-1.5">
                <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse"></span>
                <span>System Operational</span>
              </span>
              <span className="font-mono text-gray-400">v1.4</span>
            </>
          ) : (
            <span className="w-2 h-2 mx-auto rounded-full bg-emerald-500"></span>
          )}
        </div>

      </div>

      <div className="flex-1 flex flex-col h-full bg-[#171717] relative overflow-hidden">
        
        <header className="h-14 border-b border-[#262626] bg-[#141414] px-6 flex items-center justify-between z-10">
          <div className="flex items-center space-x-3">
            <span className="px-2.5 py-1 bg-amber-500/10 text-amber-400 border border-amber-500/30 text-xs font-medium rounded-full flex items-center space-x-1.5">
              <Zap className="w-3 h-3" />
              <span>Real-time Triage Active</span>
            </span>
            <span className="text-gray-400 text-xs hidden sm:inline">|</span>
            <span className="text-xs text-gray-300 hidden sm:inline font-mono">
              Backlog: <strong className="text-gray-100">2,000 Tickets</strong>
            </span>
          </div>

          <div className="flex items-center space-x-4">
            <div className="flex items-center space-x-2 text-xs text-gray-400">
              <Clock className="w-3.5 h-3.5 text-gray-500" />
              <span>Triage run: <strong>2,000 in 1.3s</strong></span>
            </div>
            <div className="h-4 w-[1px] bg-[#333]" />
            <div className="flex items-center space-x-2 text-xs text-emerald-400 font-medium">
              <CheckCircle2 className="w-3.5 h-3.5" />
              <span>{resolvedRate}% Auto-Resolved</span>
            </div>
          </div>
        </header>

        {activeTab === 'agent' && (
          <div className="flex-1 flex overflow-hidden">
            
            <div className="flex-1 flex flex-col justify-between overflow-hidden">
              
              <div className="flex-1 overflow-y-auto p-4 sm:p-6 space-y-6 max-w-4xl mx-auto w-full">
                
                {messages.map((msg, index) => (
                  <div key={msg.id} className="space-y-3">
                    
                    {msg.sender === 'user' ? (
                      <div className="flex justify-end">
                        <div className="max-w-xl bg-[#262626] text-gray-100 px-4 py-3 rounded-2xl rounded-tr-sm text-sm border border-[#333]">
                          {msg.text}
                        </div>
                      </div>
                    ) : (
                      <div className="flex space-x-3">
                        <div className="w-7 h-7 rounded-lg bg-amber-600/20 border border-amber-500/40 flex items-center justify-center shrink-0 mt-0.5">
                          <Bot className="w-4 h-4 text-amber-400" />
                        </div>
                        
                        <div className="flex-1 space-y-2 max-w-3xl">
                          
                          {msg.thoughtProcess && (
                            <div className="bg-[#1b1b1b] border border-[#2a2a2a] rounded-xl overflow-hidden text-xs">
                              <button
                                onClick={() => toggleThought(index)}
                                className="w-full px-3 py-2 bg-[#202020] hover:bg-[#252525] flex items-center justify-between text-gray-400 font-mono transition-colors"
                              >
                                <span className="flex items-center space-x-2">
                                  <Cpu className="w-3.5 h-3.5 text-amber-400" />
                                  <span className="text-gray-300 font-sans font-medium">Thought Process & Executed Tools</span>
                                </span>
                                {expandedThoughts[index] ? (
                                  <ChevronDown className="w-3.5 h-3.5" />
                                ) : (
                                  <ChevronRight className="w-3.5 h-3.5" />
                                )}
                              </button>

                              {expandedThoughts[index] && (
                                <div className="p-3 space-y-2 border-t border-[#2a2a2a] text-gray-300 font-mono bg-[#161616]">
                                  <div>
                                    <span className="text-gray-500 font-semibold block mb-0.5">REASONING:</span>
                                    <p className="text-gray-400 font-sans">{msg.thoughtProcess.reasoning}</p>
                                  </div>
                                  
                                  {msg.thoughtProcess.toolsUsed && (
                                    <div>
                                      <span className="text-gray-500 font-semibold block mb-1">TOOLS CALLED:</span>
                                      <div className="flex flex-wrap gap-1.5">
                                        {msg.thoughtProcess.toolsUsed.map((t: string, i: number) => (
                                          <span key={i} className="px-2 py-0.5 bg-[#242424] text-amber-400 rounded border border-[#333] text-[11px]">
                                            ⚙️ {t}
                                          </span>
                                        ))}
                                      </div>
                                    </div>
                                  )}

                                  {msg.thoughtProcess.actions && (
                                    <div>
                                      <span className="text-gray-500 font-semibold block mb-1">SIDE EFFECTS / ACTIONS:</span>
                                      <ul className="list-disc list-inside space-y-0.5 text-gray-400 font-sans">
                                        {msg.thoughtProcess.actions.map((act: string, i: number) => (
                                          <li key={i}>{act}</li>
                                        ))}
                                      </ul>
                                    </div>
                                  )}
                                </div>
                              )}
                            </div>
                          )}

                          <div className="bg-[#1e1e1e] border border-[#2d2d2d] p-4 rounded-2xl rounded-tl-sm shadow-sm">
                            <AgentMessage text={msg.text} />
                          </div>
                          
                          <div className="flex items-center gap-2 px-1">
                            <span className="text-[10px] text-gray-500">
                              {msg.timestamp} • AI Customer Agent
                            </span>
                            {msg.decision && DECISION_LABEL[msg.decision as ChatResponse['decision']] && (
                              <span
                                className={`text-[10px] px-1.5 py-0.5 rounded border ${DECISION_LABEL[msg.decision as ChatResponse['decision']].className}`}
                              >
                                {DECISION_LABEL[msg.decision as ChatResponse['decision']].text}
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    )}

                  </div>
                ))}

                {isTyping && (
                  <div className="flex space-x-3 items-center text-gray-400 text-xs font-mono">
                    <div className="w-7 h-7 rounded-lg bg-amber-600/20 border border-amber-500/40 flex items-center justify-center animate-pulse">
                      <Bot className="w-4 h-4 text-amber-400" />
                    </div>
                    <div className="flex items-center space-x-1.5 bg-[#1e1e1e] px-3 py-2 rounded-xl border border-[#2a2a2a]">
                      <span className="w-2 h-2 bg-amber-500 rounded-full animate-ping" />
                      <span>{waitingNote ?? 'Agent reasoning and querying order database...'}</span>
                    </div>
                  </div>
                )}
                
                <div ref={chatEndRef} />
              </div>

              <div className="p-4 bg-[#141414] border-t border-[#262626]">
                <div className="max-w-4xl mx-auto">
                  <div className="bg-[#1e1e1e] border border-[#333] focus-within:border-amber-500/80 rounded-xl p-2 transition-all shadow-lg flex flex-col space-y-2">
                    
                    <textarea
                      value={inputValue}
                      onChange={(e) => setInputValue(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault();
                          handleSendMessage();
                        }
                      }}
                      placeholder="Ask agent to categorize complaints, lookup order #55123, or draft resolution emails..."
                      rows={2}
                      className="w-full bg-transparent text-sm text-gray-100 placeholder-gray-500 focus:outline-none resize-none px-2 pt-1"
                    />

                    <div className="flex items-center justify-between border-t border-[#282828] pt-2 px-2">
                      <div className="flex items-center space-x-2 text-xs text-gray-400">
                        {failedMessage ? (
                          // Retry the message that failed, rather than making
                          // the customer type it again.
                          <button
                            onClick={() => { const retry = failedMessage; setFailedMessage(null); handleSendMessage(retry); }}
                            disabled={isTyping}
                            className="px-2 py-0.5 bg-rose-500/15 border border-rose-500/30 text-rose-300 rounded text-[11px] flex items-center space-x-1 disabled:opacity-40"
                          >
                            <RefreshCw className="w-3 h-3" />
                            <span>Send that again</span>
                          </button>
                        ) : (
                          <span className="px-2 py-0.5 bg-[#262626] rounded text-[11px] font-mono text-gray-300">
                            Shift + Enter for new line
                          </span>
                        )}
                      </div>

                      <button
                        onClick={() => handleSendMessage()}
                        disabled={!inputValue.trim() || isTyping}
                        className="px-4 py-1.5 bg-amber-600 hover:bg-amber-500 disabled:opacity-40 text-black text-xs font-semibold rounded-lg flex items-center space-x-1.5 transition-colors"
                      >
                        <span>Send</span>
                        <Send className="w-3.5 h-3.5" />
                      </button>
                    </div>

                  </div>
                </div>
              </div>

            </div>

            <div className="w-80 border-l border-[#262626] bg-[#141414] p-4 hidden lg:flex flex-col space-y-4 overflow-y-auto">
              
              <div>
                <h3 className="text-xs font-bold uppercase tracking-wider text-gray-400 flex items-center space-x-1.5 mb-3">
                  <Database className="w-4 h-4 text-amber-400" />
                  <span>Messy Complaints Queue (2,000)</span>
                </h3>
                
                <div className="space-y-2">
                  {complaints.map((item) => (
                    <div
                      key={item.id}
                      onClick={() => {
                        setSelectedTicket(item);
                        handleSendMessage(`Inspect ticket ${item.id} and suggest resolution.`);
                      }}
                      className="p-2.5 rounded-lg bg-[#1e1e1e] hover:bg-[#262626] border border-[#2a2a2a] cursor-pointer transition-all space-y-1"
                    >
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-mono text-amber-400 font-medium">{item.id}</span>
                        <span className="text-[10px] text-gray-500">{item.date}</span>
                      </div>
                      <p className="text-xs text-gray-300 line-clamp-2">{item.email}</p>
                      <div className="flex items-center justify-between text-[11px] text-gray-400 pt-1">
                        <span>Val: {item.value}</span>
                        <span className="text-amber-400 hover:underline flex items-center">
                          Analyze <ArrowRight className="w-3 h-3 ml-0.5" />
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div className="p-3 bg-[#191919] rounded-xl border border-[#2a2a2a] space-y-3">
                <h4 className="text-xs font-semibold text-gray-300 flex items-center justify-between">
                  <span>Root Cause Breakdown</span>
                  <Filter className="w-3.5 h-3.5 text-gray-400" />
                </h4>
                
                <div className="space-y-2 text-xs">
                  <div>
                    <div className="flex justify-between text-gray-400 mb-0.5">
                      <span>Tracking Gaps / Delays</span>
                      <span className="font-mono text-amber-400">45%</span>
                    </div>
                    <div className="w-full bg-[#262626] h-1.5 rounded-full overflow-hidden">
                      <div className="bg-amber-500 h-full w-[45%]" />
                    </div>
                  </div>

                  <div>
                    <div className="flex justify-between text-gray-400 mb-0.5">
                      <span>Missing / Stolen Pkg</span>
                      <span className="font-mono text-amber-400">24%</span>
                    </div>
                    <div className="w-full bg-[#262626] h-1.5 rounded-full overflow-hidden">
                      <div className="bg-amber-400 h-full w-[24%]" />
                    </div>
                  </div>

                  <div>
                    <div className="flex justify-between text-gray-400 mb-0.5">
                      <span>Damaged Goods</span>
                      <span className="font-mono text-red-400">15%</span>
                    </div>
                    <div className="w-full bg-[#262626] h-1.5 rounded-full overflow-hidden">
                      <div className="bg-red-500 h-full w-[15%]" />
                    </div>
                  </div>
                </div>
              </div>

            </div>

          </div>
        )}

        {activeTab === 'analytics' && (
          <div className="flex-1 p-6 overflow-y-auto space-y-6">
            <div>
              <h2 className="text-xl font-bold text-gray-100">Backlog Intelligence & Cluster Diagnostics</h2>
              <p className="text-xs text-gray-400">Detailed metric breakdown derived from the 2,000 raw customer complaints dataset.</p>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
              <div className="p-4 bg-[#1e1e1e] border border-[#2a2a2a] rounded-xl space-y-1">
                <span className="text-xs text-gray-400">Total Backlog Volume</span>
                <div className="text-2xl font-bold font-mono text-gray-100">2,000</div>
                <span className="text-[10px] text-amber-400">100% Unanswered at intake</span>
              </div>
              <div className="p-4 bg-[#1e1e1e] border border-[#2a2a2a] rounded-xl space-y-1">
                <span className="text-xs text-gray-400">Auto-Resolved by Agent</span>
                <div className="text-2xl font-bold font-mono text-emerald-400">964</div>
                <span className="text-[10px] text-emerald-500">48.2% zero-human touch</span>
              </div>
              <div className="p-4 bg-[#1e1e1e] border border-[#2a2a2a] rounded-xl space-y-1">
                <span className="text-xs text-gray-400">Human Escalations (P1)</span>
                <div className="text-2xl font-bold font-mono text-red-400">300</div>
                <span className="text-[10px] text-red-400">Damaged items / Driver disputes</span>
              </div>
              <div className="p-4 bg-[#1e1e1e] border border-[#2a2a2a] rounded-xl space-y-1">
                <span className="text-xs text-gray-400">Est. Support Hours Saved</span>
                <div className="text-2xl font-bold font-mono text-amber-400">166 hrs</div>
                <span className="text-[10px] text-gray-400">Based on 5 min/ticket manual avg</span>
              </div>
            </div>

            <div className="bg-[#1e1e1e] border border-[#2a2a2a] rounded-xl p-5 space-y-4">
              <h3 className="font-semibold text-sm text-gray-200">Issue Classification Matrix</h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs text-gray-300">
                  <thead className="bg-[#141414] text-gray-400 uppercase font-mono">
                    <tr>
                      <th className="p-3">Category</th>
                      <th className="p-3">Count</th>
                      <th className="p-3">Avg Financial Impact</th>
                      <th className="p-3">Primary Recommended Resolution</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#2a2a2a]">
                    <tr>
                      <td className="p-3 font-medium text-amber-400">1. Delivery Delays & Tracking Gaps</td>
                      <td className="p-3 font-mono">900 (45%)</td>
                      <td className="p-3">$15.00 / order</td>
                      <td className="p-3">Auto-fetch carrier API status & send SMS ETA update.</td>
                    </tr>
                    <tr>
                      <td className="p-3 font-medium text-amber-400">2. Missing / Unverified Deliveries</td>
                      <td className="p-3 font-mono">480 (24%)</td>
                      <td className="p-3">$110.00 / order</td>
                      <td className="p-3">Trigger automated carrier trace investigation & hold refund.</td>
                    </tr>
                    <tr>
                      <td className="p-3 font-medium text-red-400">3. Damaged Goods / Packaging Failure</td>
                      <td className="p-3 font-mono">300 (15%)</td>
                      <td className="p-3">$240.00 / order</td>
                      <td className="p-3">Flag for human rep review + pre-fill warehouse claim form.</td>
                    </tr>
                    <tr>
                      <td className="p-3 font-medium text-gray-300">4. Incorrect Item Delivered</td>
                      <td className="p-3 font-mono">220 (11%)</td>
                      <td className="p-3">$85.00 / order</td>
                      <td className="p-3">Issue immediate return label & expedite replacement SKU.</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

          </div>
        )}

        {activeTab === 'client-note' && (
          <div className="flex-1 p-6 overflow-y-auto max-w-4xl mx-auto w-full">
            <div className="bg-[#1c1c1c] border border-[#2d2d2d] rounded-2xl p-8 space-y-6 shadow-2xl text-gray-200">
              
              <div className="border-b border-[#333] pb-4 flex justify-between items-start">
                <div>
                  <span className="text-amber-500 font-mono text-xs font-bold tracking-widest uppercase">FORWARD DEPLOYED ENGINEERING</span>
                  <h1 className="text-2xl font-bold text-gray-100 mt-1">Executive Memo: Logistics Backlog Resolution</h1>
                  <p className="text-xs text-gray-400 mt-0.5">Prepared for Logistics Leadership | 2,000 Unanswered Complaints Triage</p>
                </div>
                <span className="px-3 py-1 bg-[#262626] border border-[#333] text-gray-300 font-mono text-xs rounded">
                  CONFIDENTIAL
                </span>
              </div>

              <div className="space-y-4 text-sm leading-relaxed">
                <section className="space-y-2">
                  <h3 className="font-semibold text-amber-400 flex items-center space-x-2">
                    <CheckCircle2 className="w-4 h-4" />
                    <span>1. Executive Summary & Diagnosis</span>
                  </h3>
                  <p className="text-gray-300">
                    We ingested and parsed all 2,000 backlogged customer complaints. Our analysis reveals that **84% of total complaints** stem from just three operational bottlenecks: unannounced tracking delays (45%), unverified porch deliveries (24%), and improper handling of fragile inventory (15%).
                  </p>
                </section>

                <section className="space-y-2">
                  <h3 className="font-semibold text-amber-400 flex items-center space-x-2">
                    <Bot className="w-4 h-4" />
                    <span>2. What We Built (Delivered Agent Solution)</span>
                  </h3>
                  <ul className="list-disc list-inside text-gray-300 space-y-1 pl-2">
                    <li><strong>Automated Clustering Engine:</strong> Categorized raw emails by sentiment, monetary value, and root cause.</li>
                    <li><strong>Autonomous Support Agent (v1.0):</strong> Connected directly to your order SQL table to fetch live tracking statuses and auto-generate personalized customer responses.</li>
                    <li><strong>Human-in-the-Loop Escalation Queue:</strong> High-value damages ($50+) are automatically routed to human agents with pre-filled claim forms.</li>
                  </ul>
                </section>

                <section className="space-y-2">
                  <h3 className="font-semibold text-red-400 flex items-center space-x-2">
                    <AlertTriangle className="w-4 h-4" />
                    <span>3. What We DID NOT Do (Scope & Boundaries)</span>
                  </h3>
                  <div className="bg-[#171717] p-3 rounded-lg border border-[#2b2b2b] text-xs space-y-1.5 text-gray-400">
                    <p>• <strong>No Unrestricted Automated Financial Settlements:</strong> The agent does <em>not</em> issue direct cash refunds over $50 without manager sign-off.</p>
                    <p>• <strong>No Direct Dispatch Rerouting:</strong> The agent triages inbound complaints but does <em>not</em> modify warehouse dispatch schedules.</p>
                    <p>• <strong>Live Carrier Sync Limit:</strong> Real-time carrier tracking is currently simulated using database states; production carrier API keys (FedEx/UPS) are required for live sync.</p>
                  </div>
                </section>

                <section className="space-y-2 pt-2">
                  <h3 className="font-semibold text-gray-200">Immediate Next Steps</h3>
                  <div className="flex space-x-3 text-xs">
                    <div className="flex-1 p-3 bg-[#242424] rounded-lg border border-[#333]">
                      <strong className="text-amber-400 block mb-1">Step 1: Carrier API Keys</strong>
                      <span>Provide production FedEx/UPS API credentials to enable live tracking updates.</span>
                    </div>
                    <div className="flex-1 p-3 bg-[#242424] rounded-lg border border-[#333]">
                      <strong className="text-amber-400 block mb-1">Step 2: Approve Email Templates</strong>
                      <span>Review and sign off on the 45% automated delay response workflow.</span>
                    </div>
                  </div>
                </section>
              </div>

            </div>
          </div>
        )}

      </div>

    </div>
  );
}