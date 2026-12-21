import type { Metadata } from 'next'
import HomeClient from '@/components/home/HomeClient'
import { BENCHMARK_COUNT } from '@/lib/generated-counts'

export const metadata: Metadata = {
  title: 'BenchMax: Local LLM Benchmarking Suite',
  description:
    `Evaluate any LLM against ${BENCHMARK_COUNT} standardized benchmarks: 40k samples across code, knowledge, math, reasoning, vision, tool use and more. Works with LM Studio, Ollama, OpenAI and any compatible service. Free and open source (AGPL v3).`,
}

export default function HomePage() {
  return <HomeClient />
}
