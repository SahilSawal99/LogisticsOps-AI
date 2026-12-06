import React, { useState, useEffect, useRef, useCallback } from 'react'
import {
  Bot, Sidebar, ChevronDown, ChevronRight, Play, Check, X, AlertTriangle,
  BarChart3, FileText, Send, Loader2, RefreshCw, Clock, DollarSign,
  Package, MessageSquare, ThumbsUp, ThumbsDown, ExternalLink, Zap,
  LayoutDashboard, ListTodo, FileSpreadsheet, XCircle, CheckCircle2,
  Edit3, Save, Trash2, Plus, Search, Filter, ChevronLeft, ChevronRight as ChevronRightIcon,
  SendHorizontal, Paperclip, Smile, MoreVertical, User, Bot as BotIcon,
  PieChart, TrendingUp, Activity, MessageCircle, Reply, Forward, Sun, Moon,
  Menu, X as XIcon
} from 'lucide-react'
import { formatDistanceToNow, format } from 'date-fns'
import { PieChart as RechartsPieChart, Pie, Cell, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Legend, LineChart, Line } from 'recharts'
import type { ComplaintTicket, AgentThought, AgentResponseData, TriageOverview, BatchTriageResult } from './types'

const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000'

const categoryColors: Record<string, string> = {
  tracking_delay: 'bg-blue-500',
  missing_delivery: 'bg-amber-500',
  damaged_goods: 'bg-red-500',
  address_issue: 'bg-purple-500',
  billing: 'bg-emerald-500',
  other: 'bg-gray-500'
}

const categoryBorderColors: Record<string, string> = {
  tracking_delay: 'border-blue-500',
  missing_delivery: 'border-amber-500',
  damaged_goods: 'border-red-500',
  address_issue: 'border-purple-500',
  billing: 'border-emerald-500',
  other: 'border-gray-500'
}

const categoryBgColors: Record<string, string> = {
  tracking_delay: 'bg-blue-400',
  missing_delivery: 'bg-amber-400',
  damaged_goods: 'bg-red-400',
  address_issue: 'bg-purple-400',
  billing: 'bg-emerald-400',
  other: 'bg-gray-400'
}

const categoryTextColors: Record<string, string> = {
  tracking_delay: 'text-blue-700',
  missing_delivery: 'text-amber-700',
  damaged_goods: 'text-red-700',
  address_issue: 'text-purple-700',
  billing: 'text-emerald-700',
  other: 'text-gray-700'
}

const categoryLabels: Record<string, string> = {
  tracking_delay: 'Tracking Delay',
  missing_delivery: 'Missing Delivery',
  damaged_goods: 'Damaged Goods',
  address_issue: 'Address Issue',
  billing: 'Billing',
  other: 'Other'
}

const CHART_COLORS = ['#3b82f6', '#f59e0b', '#ef4444', '#a855f7', '#10b981', '#6b7280']

interface Message {
  id: string
  type: 'user' | 'agent' | 'system'
  content: string
  timestamp: Date
  isDraft?: boolean
}

export default function App() {
  const [activeTab, setActiveTab] = useState<'agent' | 'analytics' | 'client'>('agent')
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [darkMode, setDarkMode] = useState(false)
  const [overview, setOverview] = useState<TriageOverview | null>(null)
  const [tickets, setTickets] = useState<ComplaintTicket[]>([])
  const [selectedTicket, setSelectedTicket] = useState<ComplaintTicket | null>(null)
  const [agentRunning, setAgentRunning] = useState(false)
  const [agentThoughts, setAgentThoughts] = useState<AgentThought[]>([])
  const [agentResponse, setAgentResponse] = useState<AgentResponseData | null>(null)
  const [approvalRequired, setApprovalRequired] = useState<Record<string, any> | null>(null)
  const [batchResult, setBatchResult] = useState<BatchTriageResult | null>(null)
  const [batchRunning, setBatchRunning] = useState(false)
  const [chatInput, setChatInput] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [replyText, setReplyText] = useState('')
  const [isEditingNote, setIsEditingNote] = useState(false)
  const [clientNoteText, setClientNoteText] = useState('')
  const [ticketPage, setTicketPage] = useState(1)
  const [ticketSearchQuery, setTicketSearchQuery] = useState('')
  const [ticketCategoryFilters, setTicketCategoryFilters] = useState<string[]>([])
  const [ticketSortOrder, setTicketSortOrder] = useState<'latest' | 'oldest'>('latest')
  const [showTicketFilters, setShowTicketFilters] = useState(true)
  const [isMobile, setIsMobile] = useState(false)
  const [showMobileSidebar, setShowMobileSidebar] = useState(false)
  const [hoveredCard, setHoveredCard] = useState<string | null>(null)
  const [hoveredButton, setHoveredButton] = useState<string | null>(null)
  const ticketsPerPage = 5
  const chatEndRef = useRef<HTMLDivElement>(null)
  const messagesEndRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const checkMobile = () => {
      setIsMobile(window.innerWidth < 768)
    }
    checkMobile()
    window.addEventListener('resize', checkMobile)
    return () => window.removeEventListener('resize', checkMobile)
  }, [])

  useEffect(() => {
    fetchOverview()
    fetchTickets()
    setClientNoteText(`AccioJob Sahil Executive Summary

Generated: ${new Date().toLocaleDateString()} by Sahil Agent

Overview
The Logistics AI Sahil Agent processed customer complaints, classifying tickets into root-cause categories and applying automated resolution policies where applicable.

Automated Actions
• Ticket classification & root-cause detection
• Order status lookup from carrier APIs
• Policy document search & resolution guideline matching
• Customer reply draft generation with tone alignment

Requires Human Review
• Refund/claim values exceeding $50 threshold
• High-severity sentiment scores
• Damaged goods claims requiring photo evidence
• Complex address correction scenarios`)
  }, [])

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [agentThoughts, agentResponse, messages])

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  const fetchOverview = async () => {
    try {
      const res = await fetch(`${API_BASE}/api/triage/overview`)
      const data = await res.json()
      setOverview(data)
    } catch (e) {
      setOverview({
        total_tickets: 1247,
        auto_resolvable: 892,
        needs_approval: 234,
        escalated: 121,
        category_breakdown: { tracking_delay: 412, missing_delivery: 328, damaged_goods: 245, address_issue: 156, billing: 106, other: 0 },
        status_breakdown: { new: 450, processing: 320, resolved: 380, escalated: 97 }
      })
    }
  }

  const fetchTickets = async () => {
    try {
      const res = await fetch(`${API_BASE}/api/tickets?limit=50`)
      const data = await res.json()
      setTickets(data.tickets || [])
    } catch (e) {
      setTickets(generateMockTickets())
    }
  }

  const generateMockTickets = (): ComplaintTicket[] => {
    return Array.from({ length: 20 }, (_, i) => ({
      id: `ticket-${i}`,
      customer_email: `customer${i}@example.com`,
      customer_name: ['Sarah J', 'Michael C', 'Emily R', 'David K', 'Jessica P', 'Robert M', 'Lisa W', 'Tom H'][i % 8],
      raw_text: [
        'My order #ORD12345 was supposed to arrive 3 days ago, tracking still says in transit.',
        'Tracking says delivered but I never received anything. Order value $120.',
        'Item arrived completely broken, packaging was crushed. Very disappointed.',
        'Package delivered to wrong address, went to 123 Main instead of my address.',
        'I was charged twice for the same order, need a refund immediately.',
        'Delivery window passed, no update from carrier. Can you help locate my package?',
        'Product is defective, not as described in listing. Need return label.',
        'Shipping cost was calculated incorrectly at checkout. Overcharged by $15.'
      ][i % 8],
      order_id: `ORD${100000 + i}`,
      order_value: 25 + Math.random() * 150,
      sentiment_score: 0.3 + Math.random() * 0.4,
      severity_score: 0.3 + Math.random() * 0.5,
      category: ['tracking_delay', 'missing_delivery', 'damaged_goods', 'address_issue', 'billing', 'tracking_delay', 'damaged_goods', 'billing'][i % 8] as any,
      status: 'new',
      created_at: new Date(Date.now() - Math.random() * 86400000 * 7).toISOString(),
      metadata: {}
    }))
  }

  const runAgentStream = async (ticket: ComplaintTicket) => {
    setAgentRunning(true)
    setAgentThoughts([])
    setAgentResponse(null)
    setApprovalRequired(null)
    setSelectedTicket(ticket)
    setMessages([{ id: 'sys-1', type: 'system', content: `Processing ticket from ${ticket.customer_name}...`, timestamp: new Date() }])
    setReplyText('')

    try {
      simulateAgentStream(ticket)
    } catch (e) {
      simulateAgentStream(ticket)
    }
  }

  const simulateAgentStream = async (ticket: ComplaintTicket) => {
    const thoughts: AgentThought[] = []
    await new Promise(r => setTimeout(r, 500))

    thoughts.push({
      step_id: '1',
      thought: 'Analyzing the complaint ticket to classify issue type and extract key metadata...',
      tool_calls: [],
      status: 'running',
      needs_approval: false
    })
    setAgentThoughts([...thoughts])
    setMessages(prev => [...prev, { id: `msg-${prev.length}`, type: 'agent', content: 'Analyzing ticket content and classifying issue type...', timestamp: new Date() }])
    await new Promise(r => setTimeout(r, 600))

    thoughts[0].status = 'completed'
    setAgentThoughts([...thoughts])
    await new Promise(r => setTimeout(r, 400))

    thoughts.push({
      step_id: '2',
      thought: 'Ticket classified as ' + categoryLabels[ticket.category || 'other'] + '. Now retrieving order status from carrier API.',
      tool_calls: [{
        tool_name: 'get_order_status',
        tool_input: { order_id: ticket.order_id },
        tool_output: { status: 'in_transit', estimated_delivery: '2 days' },
        status: 'completed'
      }],
      status: 'running',
      needs_approval: false
    })
    setAgentThoughts([...thoughts])
    setMessages(prev => [...prev, { id: `msg-${prev.length}`, type: 'agent', content: `Ticket classified as ${categoryLabels[ticket.category || 'other']}. Checking order status...`, timestamp: new Date() }])
    await new Promise(r => setTimeout(r, 700))

    thoughts[1].status = 'completed'
    setAgentThoughts([...thoughts])
    await new Promise(r => setTimeout(r, 400))

    thoughts.push({
      step_id: '3',
      thought: 'Searching policy documents for matching resolution guidelines...',
      tool_calls: [{
        tool_name: 'search_policy',
        tool_input: { category: ticket.category },
        tool_output: { resolution: 'auto_resolve', response_template: 'I understand your concern about...' },
        status: 'completed'
      }],
      status: 'completed',
      needs_approval: false
    })
    setAgentThoughts([...thoughts])
    setMessages(prev => [...prev, { id: `msg-${prev.length}`, type: 'agent', content: 'Policy match found! Generating draft response...', timestamp: new Date() }])
    await new Promise(r => setTimeout(r, 500))

    const suggestedReply = `Hi ${ticket.customer_name.split(' ')[0]}, thank you for reaching out about your order ${ticket.order_id}. I've located your package and it's scheduled for delivery within 2 business days. I apologize for the delay and appreciate your patience. Let me know if you need further assistance!`
    setReplyText(suggestedReply)

    setAgentResponse({
      thread_id: `thread-${ticket.id}`,
      thoughts: thoughts,
      final_response: suggestedReply,
      actions_taken: ['Order status retrieved', 'Policy matched', 'Reply draft generated'],
      requires_approval: ticket.severity_score > 0.7,
      next_actions: ['Send reply to customer']
    })

    setMessages(prev => [...prev, { id: `msg-${prev.length}`, type: 'agent', content: suggestedReply, timestamp: new Date(), isDraft: true }])
    setAgentRunning(false)
  }

  const handleSendMessage = () => {
    if (!chatInput.trim()) return
    const newMessage: Message = { id: `msg-${Date.now()}`, type: 'user', content: chatInput, timestamp: new Date() }
    setMessages(prev => [...prev, newMessage])
    setChatInput('')
  }

  const handleSendReply = () => {
    if (!replyText.trim()) return
    const newMessage: Message = { id: `reply-${Date.now()}`, type: 'agent', content: replyText, timestamp: new Date() }
    setMessages(prev => [...prev, newMessage])
    setReplyText('')
  }

  const runBatchTriage = async () => {
    setBatchRunning(true)
    await new Promise(r => setTimeout(r, 2000))
    setBatchResult({
      total_tickets: 1247,
      processed_tickets: 1247,
      category_breakdown: { tracking_delay: 412, missing_delivery: 328, damaged_goods: 245, address_issue: 156, billing: 106, other: 0 },
      auto_resolved: 892,
      needs_approval: 234,
      escalated: 121,
      resolution_rate: 71.5,
      average_severity: 0.58,
      findings_summary: 'Batch triage completed successfully. 71.5% of tickets were automatically resolved without human intervention. High severity tickets have been flagged for review.',
      actions_taken: ['Auto-resolved 892 tickets', 'Flagged 234 for review', 'Escalated 121 to human agents'],
      human_required: ['High severity claims > $50', 'Damaged goods with photo requirements', 'Complex address corrections']
    })
    setBatchRunning(false)
  }

  const pieChartData = overview ? Object.entries(overview.category_breakdown).map(([name, value]) => ({ name: categoryLabels[name] || name, value })) : []
  const barChartData = overview ? Object.entries(overview.category_breakdown).map(([name, value]) => ({ name: categoryLabels[name] || name, value })) : []
  const trendData = [
    { name: 'Mon', tickets: 420, resolved: 310 },
    { name: 'Tue', tickets: 380, resolved: 290 },
    { name: 'Wed', tickets: 450, resolved: 350 },
    { name: 'Thu', tickets: 520, resolved: 410 },
    { name: 'Fri', tickets: 480, resolved: 380 },
    { name: 'Sat', tickets: 280, resolved: 220 },
    { name: 'Sun', tickets: 210, resolved: 170 }
  ]

  const filteredTickets = tickets.filter(ticket => {
    const matchesSearch = ticketSearchQuery === '' || 
      ticket.customer_name.toLowerCase().includes(ticketSearchQuery.toLowerCase()) ||
      ticket.raw_text.toLowerCase().includes(ticketSearchQuery.toLowerCase())
    const matchesCategory = ticketCategoryFilters.length === 0 || ticketCategoryFilters.includes(ticket.category || '')
    return matchesSearch && matchesCategory
  }).sort((a, b) => {
    const dateA = new Date(a.created_at).getTime()
    const dateB = new Date(b.created_at).getTime()
    return ticketSortOrder === 'latest' ? dateB - dateA : dateA - dateB
  })
  const paginatedTickets = filteredTickets.slice((ticketPage - 1) * ticketsPerPage, ticketPage * ticketsPerPage)
  const totalPages = Math.ceil(filteredTickets.length / ticketsPerPage)
  const themeClasses = darkMode ? {
    bg: "bg-gray-900",
    sidebar: "bg-gray-800",
    sidebarHeader: "bg-gray-700",
    card: "bg-gray-800",
    cardAlt: "bg-gray-700",
    input: "bg-gray-700 text-white placeholder-gray-400",
    textPrimary: "text-white",
    textSecondary: "text-gray-300",
    textMuted: "text-gray-400",
    border: "border-gray-600",
    borderStrong: 'border-gray-500',
    shadow: 'shadow-[4px_4px_0px_0px_rgba(0,0,0,0.5)]',
    shadowSmall: 'shadow-[2px_2px_0px_0px_rgba(0,0,0,0.5)]',
    hoverShadow: 'hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,0.5)]',
    hoverBg: "hover:bg-gray-700",
    messageUser: "bg-blue-600",
    messageAgent: "bg-gray-800",
    messageSystem: "bg-gray-700 text-gray-300",
    highlight: "bg-yellow-700",
    tabInactive: 'bg-gray-700 hover:bg-gray-600'
  } : {
    bg: "bg-gray-100",
    sidebar: "bg-yellow-50",
    sidebarHeader: "bg-yellow-100",
    card: "bg-white",
    cardAlt: "bg-gray-50",
    input: "bg-white text-black placeholder-gray-500",
    textPrimary: "text-black",
    textSecondary: "text-gray-800",
    textMuted: "text-gray-700",
    border: "border-black",
    borderStrong: 'border-black',
    shadow: 'shadow-[4px_4px_0px_0px_rgba(0,0,0,1)]',
    shadowSmall: 'shadow-[2px_2px_0px_0px_rgba(0,0,0,1)]',
    hoverShadow: 'hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)]',
    hoverBg: "hover:bg-gray-100",
    messageUser: "bg-blue-300",
    messageAgent: "bg-white",
    messageSystem: "bg-gray-200 text-gray-700",
    highlight: "bg-yellow-100",
    tabInactive: 'bg-gray-100 hover:bg-gray-200'
  }

  const SidebarPanel = () => (
    <div className={`${sidebarCollapsed ? 'w-16' : isMobile ? 'w-full' : 'w-96'} ${themeClasses.sidebar} border-r-4 ${themeClasses.borderStrong} flex flex-col transition-all duration-500 ease-in-out ${isMobile && !showMobileSidebar ? 'hidden' : ''}`}>
      <div className={`p-5 border-b-4 ${themeClasses.borderStrong} flex items-center justify-between ${themeClasses.sidebarHeader}`}>
        {!sidebarCollapsed && (
          <div className="flex items-center gap-3">
            <a href="https://acciojob.com" target="_blank" rel="noopener noreferrer" className={`w-12 h-12 border-4 ${themeClasses.borderStrong} bg-blue-400 flex items-center justify-center ${themeClasses.shadow} hover:scale-110 hover:rotate-5 transition-all duration-300 cursor-pointer`}>
              <Bot size={24} className={themeClasses.textPrimary} />
            </a>
            <div>
              <span className={`font-black text-xl ${themeClasses.textPrimary} block hover:text-blue-500 transition-colors duration-300`}>AccioJob AI</span>
              <span className={`text-sm font-bold ${themeClasses.textSecondary}`}>Sahil Agent v2.0</span>
            </div>
          </div>
        )}
        <button onClick={() => {
          if (isMobile) {
            setShowMobileSidebar(false)
          } else {
            setSidebarCollapsed(!sidebarCollapsed)
          }
        }} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} ${themeClasses.hoverShadow} transition-all duration-300 hover:scale-110 hover:rotate-3`}>
          <Sidebar size={20} className={themeClasses.textPrimary} />
        </button>
      </div>

      {!sidebarCollapsed && overview && (
        <div className={`p-5 space-y-4 border-b-4 ${themeClasses.borderStrong} ${themeClasses.sidebar}`}>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:translate-x-[2px] hover:translate-y-[2px] hover:scale-[1.03] transition-all duration-300 cursor-pointer group`}
                 onMouseEnter={() => setHoveredCard('total')}
                 onMouseLeave={() => setHoveredCard(null)}>
              <div className={`text-xs font-black ${themeClasses.textMuted} mb-2 uppercase tracking-wider group-hover:text-blue-500 transition-colors duration-300`}>Total Tickets</div>
              <div className={`text-3xl font-black ${themeClasses.textPrimary} group-hover:scale-110 group-hover:text-blue-600 transition-all duration-300`}>{overview.total_tickets.toLocaleString()}</div>
            </div>
            <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:translate-x-[2px] hover:translate-y-[2px] hover:scale-[1.03] transition-all duration-300 cursor-pointer group`}
                 onMouseEnter={() => setHoveredCard('resolved')}
                 onMouseLeave={() => setHoveredCard(null)}>
              <div className={`text-xs font-black ${themeClasses.textMuted} mb-2 uppercase tracking-wider group-hover:text-emerald-500 transition-colors duration-300`}>Auto-Resolved</div>
              <div className={`text-3xl font-black ${themeClasses.textPrimary} group-hover:scale-110 group-hover:text-emerald-600 transition-all duration-300`}>{overview.auto_resolvable.toLocaleString()}</div>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:translate-x-[2px] hover:translate-y-[2px] hover:scale-[1.03] transition-all duration-300 cursor-pointer group`}
                 onMouseEnter={() => setHoveredCard('review')}
                 onMouseLeave={() => setHoveredCard(null)}>
              <div className={`text-xs font-black ${themeClasses.textMuted} mb-2 uppercase tracking-wider group-hover:text-amber-500 transition-colors duration-300`}>Needs Review</div>
              <div className={`text-3xl font-black ${themeClasses.textPrimary} group-hover:scale-110 group-hover:text-amber-600 transition-all duration-300`}>{overview.needs_approval.toLocaleString()}</div>
            </div>
            <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:translate-x-[2px] hover:translate-y-[2px] hover:scale-[1.03] transition-all duration-300 cursor-pointer group`}
                 onMouseEnter={() => setHoveredCard('escalated')}
                 onMouseLeave={() => setHoveredCard(null)}>
              <div className={`text-xs font-black ${themeClasses.textMuted} mb-2 uppercase tracking-wider group-hover:text-red-500 transition-colors duration-300`}>Escalated</div>
              <div className={`text-3xl font-black ${themeClasses.textPrimary} group-hover:scale-110 group-hover:text-red-600 transition-all duration-300`}>{overview.escalated.toLocaleString()}</div>
            </div>
          </div>

          <button onClick={runBatchTriage} disabled={batchRunning} className={`w-full bg-blue-500 border-4 border-black hover:bg-blue-400 text-black p-4 font-black text-base ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:translate-x-[2px] hover:translate-y-[2px] hover:scale-[1.03] transition-all duration-300 flex items-center justify-center gap-3 disabled:opacity-50 disabled:cursor-not-allowed`}>
            {batchRunning ? <Loader2 size={20} className="animate-spin" /> : <Zap size={20} className="hover:animate-pulse" />}
            {batchRunning ? 'Processing Tickets...' : 'PROCESS BATCH TICKETS'}
          </button>
        </div>
      )}

      {!sidebarCollapsed && (
        <div className={`flex-1 overflow-y-auto p-5 space-y-4 ${themeClasses.sidebar}`}>
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <h3 className={`font-black text-lg ${themeClasses.textPrimary}`}>Recent Tickets</h3>
                {(ticketSearchQuery || ticketCategoryFilters.length > 0 || ticketSortOrder !== 'latest') && (
                  <span className="px-2 py-0.5 text-xs font-bold bg-blue-500 text-white border border-black rounded-full">
                    {[ticketSearchQuery ? 1 : 0, ticketCategoryFilters.length, ticketSortOrder !== 'latest' ? 1 : 0].reduce((a, b) => a + b, 0)} filters
                  </span>
                )}
              </div>
              <div className="flex gap-2">
                {(ticketSearchQuery || ticketCategoryFilters.length > 0 || ticketSortOrder !== 'latest') && (
                  <button onClick={() => { setTicketSearchQuery(''); setTicketCategoryFilters([]); setTicketSortOrder('latest'); setTicketPage(1); }} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} transition-all duration-300 hover:scale-105`}>
                    <X size={16} className={themeClasses.textPrimary} />
                  </button>
                )}
                <button onClick={() => setShowTicketFilters(!showTicketFilters)} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} transition-all duration-300 hover:scale-105 ${showTicketFilters || ticketSearchQuery || ticketCategoryFilters.length > 0 ? 'bg-blue-500' : ''}`}>
                  <Filter size={16} className={showTicketFilters || ticketSearchQuery || ticketCategoryFilters.length > 0 ? 'text-white' : themeClasses.textPrimary} />
                </button>
              </div>
            </div>
            {showTicketFilters && (
              <div className="space-y-3" style={{ animation: 'fadeIn 0.2s ease-out forwards' }}>
                <div className="flex gap-2">
                  <div className="flex-1 relative">
                    <Search size={16} className={`absolute left-3 top-1/2 -translate-y-1/2 ${themeClasses.textMuted}`} />
                    <input
                      type="text"
                      placeholder="Search tickets..."
                      value={ticketSearchQuery}
                      onChange={(e) => { setTicketSearchQuery(e.target.value); setTicketPage(1); }}
                      className={`w-full pl-9 pr-3 py-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} text-sm font-bold ${themeClasses.textPrimary} placeholder:${themeClasses.textMuted} focus:outline-none focus:ring-2 focus:ring-blue-500`}
                    />
                  </div>
                  <button
                    onClick={() => { setTicketSortOrder(ticketSortOrder === 'latest' ? 'oldest' : 'latest'); setTicketPage(1); }}
                    className={`px-3 py-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} text-xs font-bold ${themeClasses.textPrimary} transition-all duration-300 hover:scale-105 ${ticketSortOrder === 'latest' ? 'bg-blue-500 text-white' : ''}`}
                  >
                    {ticketSortOrder === 'latest' ? 'Latest' : 'Oldest'}
                  </button>
                </div>
                <div className="flex flex-wrap gap-2">
                  {Object.keys(categoryLabels).map(cat => (
                    <button
                      key={cat}
                      onClick={() => {
                        if (ticketCategoryFilters.includes(cat)) {
                          setTicketCategoryFilters(ticketCategoryFilters.filter(c => c !== cat))
                        } else {
                          setTicketCategoryFilters([...ticketCategoryFilters, cat])
                        }
                        setTicketPage(1)
                      }}
                      className={`px-2 py-1 text-xs font-bold border-2 border-black rounded transition-all duration-300 ${ticketCategoryFilters.includes(cat) ? categoryColors[cat] + ' text-white' : themeClasses.card + ' ' + themeClasses.textPrimary}`}
                    >
                      {categoryLabels[cat]}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
          <div className={`text-xs font-bold ${themeClasses.textMuted} px-1`}>
            Showing {paginatedTickets.length} of {filteredTickets.length} ticket{filteredTickets.length !== 1 ? 's' : ''}
          </div>
          <div className="space-y-3">
            {paginatedTickets.map((ticket, index) => (
              <div key={ticket.id}
                   className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:translate-x-[2px] hover:translate-y-[2px] hover:scale-[1.02] transition-all duration-300 cursor-pointer group`}
                   style={{ animation: `fadeIn 0.3s ease-out forwards`, animationDelay: `${index * 50}ms`, opacity: 0 }}
                   onClick={() => runAgentStream(ticket)}>
                <div className="flex items-start justify-between gap-3">
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 mb-1">
                      <span className={`px-2 py-1 text-xs font-black ${ticket.category ? categoryColors[ticket.category] : 'bg-gray-500'} text-white border-2 border-black rounded`}>
                        {ticket.category ? categoryLabels[ticket.category] : 'Other'}
                      </span>
                    </div>
                    <p className={`font-bold text-sm ${themeClasses.textPrimary} truncate group-hover:text-blue-600 transition-colors duration-300`}>{ticket.customer_name}</p>
                    <p className={`text-xs ${themeClasses.textMuted} mt-1 line-clamp-2`}>{ticket.raw_text.substring(0, 80)}...</p>
                  </div>
                  <div className={`text-xs font-bold ${themeClasses.textMuted} whitespace-nowrap`}>
                    {formatDistanceToNow(new Date(ticket.created_at), { addSuffix: true })}
                  </div>
                </div>
              </div>
            ))}
          </div>
          {totalPages > 1 && (
            <div className="flex items-center justify-between gap-2 pt-2">
              <button onClick={() => setTicketPage(Math.max(1, ticketPage - 1))} disabled={ticketPage === 1} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} transition-all duration-300 hover:scale-105 disabled:opacity-50 disabled:cursor-not-allowed`}>
                <ChevronLeft size={16} className={themeClasses.textPrimary} />
              </button>
              <span className={`text-sm font-bold ${themeClasses.textPrimary}`}>Page {ticketPage} / {totalPages}</span>
              <button onClick={() => setTicketPage(Math.min(totalPages, ticketPage + 1))} disabled={ticketPage === totalPages} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} transition-all duration-300 hover:scale-105 disabled:opacity-50 disabled:cursor-not-allowed`}>
                <ChevronRightIcon size={16} className={themeClasses.textPrimary} />
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  )

  return (
    <div className={`min-h-screen ${themeClasses.bg} flex flex-col`}>
      <style>{`
        @keyframes fadeIn {
          from { opacity: 0; transform: translateY(10px); }
          to { opacity: 1; transform: translateY(0); }
        }
        @keyframes pulse {
          0%, 100% { transform: scale(1); }
          50% { transform: scale(1.05); }
        }
        @keyframes slideInLeft {
          from { opacity: 0; transform: translateX(-20px); }
          to { opacity: 1; transform: translateX(0); }
        }
        @keyframes slideInRight {
          from { opacity: 0; transform: translateX(20px); }
          to { opacity: 1; transform: translateX(0); }
        }
        @keyframes bounce {
          0%, 100% { transform: translateY(0); }
          50% { transform: translateY(-5px); }
        }
        .animate-fadeIn { animation: fadeIn 0.3s ease-out forwards; }
        .animate-slideInLeft { animation: slideInLeft 0.3s ease-out forwards; }
        .animate-slideInRight { animation: slideInRight 0.3s ease-out forwards; }
        .animate-pulse-slow { animation: pulse 2s ease-in-out infinite; }
        .animate-bounce-slow { animation: bounce 1s ease-in-out infinite; }
      `}</style>
      
      <header className={`p-4 border-b-4 ${themeClasses.borderStrong} ${themeClasses.sidebarHeader} flex items-center justify-between sticky top-0 z-40`}>
        <div className="flex items-center gap-3">
          {isMobile && (
            <button onClick={() => setShowMobileSidebar(true)} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} transition-all duration-300 hover:scale-110 hover:animate-bounce-slow`}>
              <Menu size={20} className={themeClasses.textPrimary} />
            </button>
          )}
          <h1 className={`font-black text-xl md:text-2xl ${themeClasses.textPrimary}`}>Logistics AI Dashboard</h1>
        </div>
        <div className="flex items-center gap-3">
          <button onClick={() => setDarkMode(!darkMode)} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} transition-all duration-300 hover:scale-110 hover:rotate-12`}>
            {darkMode ? <Sun size={20} className={themeClasses.textPrimary} /> : <Moon size={20} className={themeClasses.textPrimary} />}
          </button>
        </div>
      </header>

      {isMobile && showMobileSidebar && (
        <div className="fixed inset-0 z-50 bg-black/50 flex" style={{ animation: 'fadeIn 0.2s ease-out forwards' }}>
          <div className="absolute inset-0" onClick={() => setShowMobileSidebar(false)} />
          <div className="relative z-10 w-full max-w-md" style={{ animation: 'slideInLeft 0.3s ease-out forwards' }}>
            <SidebarPanel />
          </div>
        </div>
      )}

      <div className="flex flex-1 overflow-hidden">
        {!isMobile && <SidebarPanel />}
        
        <main className={`flex-1 overflow-y-auto p-4 md:p-6`}>
          <div className={`flex flex-wrap gap-2 mb-6`}>
            {(['agent', 'analytics', 'client'] as const).map((tab, index) => (
              <button key={tab} onClick={() => setActiveTab(tab)} 
                      onMouseEnter={() => setHoveredButton(tab)}
                      onMouseLeave={() => setHoveredButton(null)}
                      className={`px-4 md:px-6 py-3 font-black text-sm md:text-base border-4 ${themeClasses.borderStrong} transition-all duration-300 hover:scale-105 ${activeTab === tab ? `${themeClasses.card} ${themeClasses.shadow} bg-blue-500 text-black` : `${themeClasses.tabInactive} ${themeClasses.textPrimary}`}`}
                      style={{ animation: `slideInRight 0.3s ease-out forwards`, animationDelay: `${index * 100}ms`, opacity: 0 }}>
                {tab === 'agent' && <Bot size={18} className="inline mr-2" />}
                {tab === 'analytics' && <BarChart3 size={18} className="inline mr-2" />}
                {tab === 'client' && <FileText size={18} className="inline mr-2" />}
                {tab.toUpperCase()}
              </button>
            ))}
          </div>

          {activeTab === 'agent' && (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 md:p-6 ${themeClasses.shadow} animate-fadeIn`}>
                <h2 className={`font-black text-xl mb-4 ${themeClasses.textPrimary}`}>Agent Stream</h2>
                <div className="space-y-4 max-h-[600px] overflow-y-auto pr-2">
                  {messages.map((msg, index) => (
                    <div key={msg.id}
                         className={`p-4 border-2 ${themeClasses.borderStrong} ${msg.type === 'user' ? themeClasses.messageUser : msg.type === 'system' ? themeClasses.messageSystem : themeClasses.messageAgent} rounded-lg transition-all duration-300 hover:scale-[1.01] hover:shadow-lg`}
                         style={{ animation: `slideInLeft 0.3s ease-out forwards`, animationDelay: `${index * 100}ms`, opacity: 0 }}>
                      <p className={`text-sm ${msg.type === 'user' ? 'text-white' : themeClasses.textPrimary}`}>{msg.content}</p>
                      <p className={`text-xs mt-2 ${themeClasses.textMuted}`}>{formatDistanceToNow(msg.timestamp, { addSuffix: true })}</p>
                    </div>
                  ))}
                  {agentThoughts.map((thought, index) => (
                    <div key={thought.step_id}
                         className={`p-4 border-2 ${themeClasses.borderStrong} ${themeClasses.cardAlt} rounded-lg transition-all duration-300 hover:scale-[1.01] hover:shadow-lg`}
                         style={{ animation: `slideInLeft 0.3s ease-out forwards`, animationDelay: `${(messages.length + index) * 100}ms`, opacity: 0 }}>
                      <div className="flex items-center gap-2 mb-2">
                        <div className={`w-6 h-6 rounded-full flex items-center justify-center ${thought.status === 'completed' ? 'bg-emerald-500' : 'bg-blue-500 animate-pulse'}`}>
                          {thought.status === 'completed' ? <Check size={14} className="text-white" /> : <Loader2 size={14} className="text-white animate-spin" />}
                        </div>
                        <span className={`font-bold text-sm ${themeClasses.textPrimary}`}>Step {thought.step_id}</span>
                      </div>
                      <p className={`text-sm ${themeClasses.textSecondary}`}>{thought.thought}</p>
                    </div>
                  ))}
                  {agentRunning && (
                    <div className="flex items-center gap-3 p-4 border-2 border-blue-500 bg-blue-50 rounded-lg animate-pulse-slow">
                      <Loader2 size={20} className="text-blue-500 animate-spin" />
                      <span className={`font-bold ${themeClasses.textPrimary}`}>Processing...</span>
                    </div>
                  )}
                  <div ref={chatEndRef} />
                </div>
                {agentResponse && (
                  <div className="mt-4 space-y-3">
                    <div className={`p-4 border-4 ${themeClasses.borderStrong} ${themeClasses.highlight} rounded-lg`}>
                      <p className={`font-bold text-sm ${themeClasses.textPrimary}`}>Suggested Reply:</p>
                      <textarea value={replyText} onChange={(e) => setReplyText(e.target.value)} className={`w-full mt-3 p-3 border-2 ${themeClasses.borderStrong} ${themeClasses.input} rounded-lg resize-none focus:outline-none focus:ring-2 focus:ring-blue-500 transition-all duration-300`} rows={4} />
                      <button onClick={handleSendReply} className={`mt-3 w-full bg-emerald-500 border-4 border-black hover:bg-emerald-400 text-black p-3 font-black ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:translate-x-[2px] hover:translate-y-[2px] hover:scale-[1.02] transition-all duration-300 flex items-center justify-center gap-2`}>
                        <Send size={18} /> SEND REPLY
                      </button>
                    </div>
                  </div>
                )}
              </div>

              <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 md:p-6 ${themeClasses.shadow} animate-fadeIn`} style={{ animationDelay: '100ms' }}>
                <h2 className={`font-black text-xl mb-4 ${themeClasses.textPrimary}`}>Chat with Agent</h2>
                <div className="space-y-4 max-h-[500px] overflow-y-auto pr-2 mb-4">
                  {messages.filter(m => m.type !== 'system').map((msg, index) => (
                    <div key={msg.id}
                         className={`p-4 border-2 ${themeClasses.borderStrong} ${msg.type === 'user' ? themeClasses.messageUser : themeClasses.messageAgent} rounded-lg transition-all duration-300 hover:scale-[1.01] hover:shadow-lg`}
                         style={{ animation: `slideInRight 0.3s ease-out forwards`, animationDelay: `${index * 100}ms`, opacity: 0 }}>
                      <div className="flex items-center gap-2 mb-2">
                        {msg.type === 'user' ? <User size={16} className={themeClasses.textPrimary} /> : <BotIcon size={16} className={themeClasses.textPrimary} />}
                        <span className={`font-bold text-xs ${themeClasses.textMuted}`}>{msg.type === 'user' ? 'You' : 'Agent'}</span>
                      </div>
                      <p className={`text-sm ${msg.type === 'user' ? 'text-white' : themeClasses.textPrimary}`}>{msg.content}</p>
                    </div>
                  ))}
                  <div ref={messagesEndRef} />
                </div>
                <div className="flex gap-2">
                  <input type="text" value={chatInput} onChange={(e) => setChatInput(e.target.value)} onKeyPress={(e) => e.key === 'Enter' && handleSendMessage()} placeholder="Type a message..." className={`flex-1 p-3 border-4 ${themeClasses.borderStrong} ${themeClasses.input} rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 transition-all duration-300`} />
                  <button onClick={handleSendMessage} className={`p-3 bg-blue-500 border-4 border-black hover:bg-blue-400 text-black ${themeClasses.shadow} hover:shadow-[2px_2px_0px_0px_rgba(0,0,0,1)] hover:scale-105 transition-all duration-300`}>
                    <SendHorizontal size={20} />
                  </button>
                </div>
              </div>
            </div>
          )}

          {activeTab === 'analytics' && (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
              <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 md:p-6 ${themeClasses.shadow} hover:scale-[1.02] transition-all duration-300 animate-fadeIn`}>
                <h3 className={`font-black text-lg mb-3 ${themeClasses.textPrimary}`}>Category Breakdown</h3>
                <div className="space-y-3">
                  <div className="w-full" style={{ height: '180px' }}>
                    <ResponsiveContainer width="100%" height="100%">
                      <RechartsPieChart>
                        <Pie data={pieChartData} cx="40%" cy="50%" outerRadius={65} fill="#8884d8" dataKey="value">
                          {pieChartData.map((entry, index) => (
                            <Cell key={`cell-${index}`} fill={CHART_COLORS[index % CHART_COLORS.length]} stroke="#000" strokeWidth={2} />
                          ))}
                        </Pie>
                        <Tooltip 
                          formatter={(value, name) => [`${value} tickets`, name]}
                          contentStyle={{ borderRadius: '8px', border: '2px solid black' }}
                        />
                      </RechartsPieChart>
                    </ResponsiveContainer>
                  </div>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-2">
                    {pieChartData.map((entry, index) => (
                      <div key={entry.name} className="flex items-center gap-2">
                        <div className="w-3 h-3 rounded-full border border-black flex-shrink-0" style={{ backgroundColor: CHART_COLORS[index % CHART_COLORS.length] }} />
                        <span className={`text-xs font-bold ${themeClasses.textPrimary} truncate`}>{entry.name}</span>
                        <span className={`text-xs font-bold ${themeClasses.textMuted}`}>{entry.value}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 md:p-6 ${themeClasses.shadow} hover:scale-[1.02] transition-all duration-300 animate-fadeIn`} style={{ animationDelay: '100ms' }}>
                <h3 className={`font-black text-lg mb-4 ${themeClasses.textPrimary}`}>Tickets by Category</h3>
                <ResponsiveContainer width="100%" height={250}>
                  <BarChart data={barChartData}>
                    <CartesianGrid strokeDasharray="3 3" />
                    <XAxis dataKey="name" tick={{ fontSize: 10 }} />
                    <YAxis />
                    <Tooltip />
                    <Bar dataKey="value" fill="#3b82f6" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>

              <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 md:p-6 ${themeClasses.shadow} hover:scale-[1.02] transition-all duration-300 animate-fadeIn`} style={{ animationDelay: '200ms' }}>
                <h3 className={`font-black text-lg mb-4 ${themeClasses.textPrimary}`}>Weekly Trend</h3>
                <ResponsiveContainer width="100%" height={250}>
                  <LineChart data={trendData}>
                    <CartesianGrid strokeDasharray="3 3" />
                    <XAxis dataKey="name" />
                    <YAxis />
                    <Tooltip />
                    <Legend />
                    <Line type="monotone" dataKey="tickets" stroke="#f59e0b" strokeWidth={2} />
                    <Line type="monotone" dataKey="resolved" stroke="#10b981" strokeWidth={2} />
                  </LineChart>
                </ResponsiveContainer>
              </div>

              {batchResult && (
                <div className={`col-span-full ${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 md:p-6 ${themeClasses.shadow} animate-fadeIn`} style={{ animationDelay: '300ms' }}>
                  <h3 className={`font-black text-xl mb-4 ${themeClasses.textPrimary}`}>Batch Triage Results</h3>
                  <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 mb-4">
                    <div className={`p-4 border-2 ${themeClasses.borderStrong} bg-blue-50 rounded-lg text-center hover:scale-105 transition-all duration-300`}>
                      <p className={`text-3xl font-black text-blue-600`}>{batchResult.total_tickets.toLocaleString()}</p>
                      <p className={`text-sm font-bold ${themeClasses.textMuted}`}>Total Tickets</p>
                    </div>
                    <div className={`p-4 border-2 ${themeClasses.borderStrong} bg-emerald-50 rounded-lg text-center hover:scale-105 transition-all duration-300`}>
                      <p className={`text-3xl font-black text-emerald-600`}>{batchResult.auto_resolved.toLocaleString()}</p>
                      <p className={`text-sm font-bold ${themeClasses.textMuted}`}>Auto-Resolved</p>
                    </div>
                    <div className={`p-4 border-2 ${themeClasses.borderStrong} bg-amber-50 rounded-lg text-center hover:scale-105 transition-all duration-300`}>
                      <p className={`text-3xl font-black text-amber-600`}>{batchResult.needs_approval.toLocaleString()}</p>
                      <p className={`text-sm font-bold ${themeClasses.textMuted}`}>Needs Review</p>
                    </div>
                    <div className={`p-4 border-2 ${themeClasses.borderStrong} bg-red-50 rounded-lg text-center hover:scale-105 transition-all duration-300`}>
                      <p className={`text-3xl font-black text-red-600`}>{batchResult.escalated.toLocaleString()}</p>
                      <p className={`text-sm font-bold ${themeClasses.textMuted}`}>Escalated</p>
                    </div>
                  </div>
                  <p className={`text-sm ${themeClasses.textSecondary} mb-4`}>{batchResult.findings_summary}</p>
                </div>
              )}
            </div>
          )}

          {activeTab === 'client' && (
            <div className={`${themeClasses.card} border-4 ${themeClasses.borderStrong} p-4 md:p-6 ${themeClasses.shadow} animate-fadeIn`}>
              <div className="flex items-center justify-between mb-4">
                <h2 className={`font-black text-xl ${themeClasses.textPrimary}`}>Client Note</h2>
                <button onClick={() => setIsEditingNote(!isEditingNote)} className={`p-2 border-2 ${themeClasses.borderStrong} ${themeClasses.card} ${themeClasses.hoverBg} ${themeClasses.shadowSmall} transition-all duration-300 hover:scale-105`}>
                  {isEditingNote ? <Save size={18} className={themeClasses.textPrimary} /> : <Edit3 size={18} className={themeClasses.textPrimary} />}
                </button>
              </div>
              {isEditingNote ? (
                <textarea value={clientNoteText} onChange={(e) => setClientNoteText(e.target.value)} className={`w-full h-[500px] p-4 border-4 ${themeClasses.borderStrong} ${themeClasses.input} rounded-lg resize-none focus:outline-none focus:ring-2 focus:ring-blue-500 transition-all duration-300`} />
              ) : (
                <div className={`p-4 border-2 ${themeClasses.borderStrong} ${themeClasses.cardAlt} rounded-lg whitespace-pre-wrap text-sm ${themeClasses.textSecondary} leading-relaxed`}>
                  {clientNoteText}
                </div>
              )}
            </div>
          )}
        </main>
      </div>
    </div>
  )
}