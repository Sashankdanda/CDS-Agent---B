import React, { useCallback, useEffect, useState } from 'react';
import { Header } from './components/layout/Header';
import { RecentPipelines } from './components/dashboard/RecentPipelines';
import { AboutProject } from './components/about/AboutProject';
import { AnalyticalCDSWorkflowPanel } from './components/analytical/AnalyticalCDSWorkflowPanel';
import { fetchHealth } from './services/api';
import { HealthStatus, SharedAnalyticalContext } from './types';

type ActiveView = 'PIPELINE' | 'ANALYTICAL' | 'ABOUT';

const EMPTY_ANALYTICAL_CONTEXT: SharedAnalyticalContext = {
  requirementText: '',
  selectedDomains: ['Sales'],
  requirementAnalysis: null,
  candidates: [],
  discoveryScores: {},
  discoveryEvidence: {},
};

export function App() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [activeView, setActiveView] = useState<ActiveView>(() => {
    try {
      return localStorage.getItem('sap_cds_active_analytical_plan_id') ? 'ANALYTICAL' : 'PIPELINE';
    } catch {
      return 'PIPELINE';
    }
  });
  const [sharedAnalyticalContext, setSharedAnalyticalContext] =
    useState<SharedAnalyticalContext>(EMPTY_ANALYTICAL_CONTEXT);

  const handleAnalyticalContextChange = useCallback((ctx: SharedAnalyticalContext) => {
    setSharedAnalyticalContext(ctx);
  }, []);

  useEffect(() => {
    let isMounted = true;
    const checkHealth = async () => {
      try {
        const data = await fetchHealth();
        if (isMounted) setHealth(data);
      } catch (err) {
        console.warn('Backend not yet reachable:', err);
      } finally {
        if (isMounted) setLoading(false);
      }
    };

    checkHealth();
    const interval = setInterval(checkHealth, 15000);
    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, []);

  return (
    <div className="flex flex-col h-screen bg-[#F4F8FC] text-[#172B4D] overflow-hidden font-sans">
      {/* Compact Top Header */}
      <Header
        health={health}
        loading={loading}
        isAboutPage={activeView === 'ABOUT'}
        isAnalyticalPage={activeView === 'ANALYTICAL'}
        onAboutClick={() => setActiveView('ABOUT')}
        onAnalyticalClick={() =>
          setActiveView((prev) => (prev === 'ANALYTICAL' ? 'PIPELINE' : 'ANALYTICAL'))
        }
      />

      {/* Main Workflow Area — Existing 13-Step Pipeline + Analytical CDS Workflow */}
      <main className="flex-1 overflow-y-auto p-4 sm:p-6 max-w-7xl mx-auto w-full">
        {activeView === 'ABOUT' ? (
          <AboutProject onBack={() => setActiveView('PIPELINE')} />
        ) : activeView === 'ANALYTICAL' ? (
          <AnalyticalCDSWorkflowPanel
            health={health}
            sharedContext={sharedAnalyticalContext}
            onBackToPipeline={() => setActiveView('PIPELINE')}
          />
        ) : (
          <RecentPipelines
            health={health}
            onAnalyticalContextChange={handleAnalyticalContextChange}
          />
        )}
      </main>
    </div>
  );
}

export default App;
