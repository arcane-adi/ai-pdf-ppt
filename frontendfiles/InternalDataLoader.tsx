/**
 * Internal Data Loader Component
 * Isolated component for fetching and consolidating internal data from multiple APIs
 * No persistence - data stored only in session runtime memory
 */

'use client';

import React, { useState, useCallback } from 'react';
import { toast } from 'sonner';
import { OperationsService } from '@/services/api/operations.service';
import { PeopleService } from '@/services/api/people.service';
import {
  ConsolidatedInternalData,
  DataSourceResult,
  DataSourceType,
} from '@/types/internalData';

export interface InternalDataLoaderHook {
  loadInternalData: () => Promise<ConsolidatedInternalData | null>;
  isLoading: boolean;
  consolidatedData: ConsolidatedInternalData | null;
  clearData: () => void;
}

/**
 * Custom hook for loading internal data
 * Returns consolidated data handler and loading state
 */
export const useInternalDataLoader = (): InternalDataLoaderHook => {
  const [isLoading, setIsLoading] = useState(false);
  const [consolidatedData, setConsolidatedData] = useState<ConsolidatedInternalData | null>(null);

  /**
   * Fetch data from a single source with error handling
   */
  const fetchDataSource = async <T,>(
    source: DataSourceType,
    fetcher: () => Promise<{ data: T; status: number }>
  ): Promise<DataSourceResult<T>> => {
    try {
      const response = await fetcher();
      return {
        source,
        value: response.data,
        status: 'success',
        timestamp: new Date().toISOString(),
      };
    } catch (error: any) {
      return {
        source,
        value: null,
        status: 'failure',
        errorMessage: error?.message || 'Unknown error occurred',
        timestamp: new Date().toISOString(),
      };
    }
  };

  /**
   * Consolidate all API responses into structured format
   */
  const consolidateData = (results: DataSourceResult[]): ConsolidatedInternalData => {
    const successCount = results.filter((r) => r.status === 'success').length;
    const failureCount = results.filter((r) => r.status === 'failure').length;

    return {
      sources: results,
      loadedAt: new Date().toISOString(),
      successCount,
      failureCount,
      totalCount: results.length,
    };
  };

  /**
   * Display toast notifications based on loading results
   */
  const showNotifications = (data: ConsolidatedInternalData) => {
    const successSources = data.sources
      .filter((s) => s.status === 'success')
      .map((s) => s.source);
    
    const failureSources = data.sources
      .filter((s) => s.status === 'failure')
      .map((s) => ({ source: s.source, error: s.errorMessage }));

    if (data.successCount === data.totalCount) {
      toast.success('Internal data loaded successfully', {
        description: `All ${data.successCount} data sources loaded: ${successSources.join(', ')}`,
        duration: 4000,
      });
    } else if (data.successCount > 0) {
      toast.warning('Internal data partially loaded', {
        description: `${data.successCount}/${data.totalCount} sources loaded successfully`,
        duration: 5000,
      });
      
      // Show individual failure messages
      failureSources.forEach(({ source, error }) => {
        toast.error(`Failed to load ${source}`, {
          description: error || 'Unknown error',
          duration: 4000,
        });
      });
    } else {
      toast.error('Failed to load internal data', {
        description: 'All data sources failed to load',
        duration: 5000,
      });
    }
  };

  /**
   * Main function to load all internal data
   */
  const loadInternalData = useCallback(async (): Promise<ConsolidatedInternalData | null> => {
    setIsLoading(true);

    try {
      // Fetch all data sources in parallel
      const results = await Promise.all([
        fetchDataSource('operations.kpis', () => OperationsService.getOperationsKPIs()),
        fetchDataSource('operations.cxi', () => OperationsService.getCXIData()),
        fetchDataSource('operations.eee', () => OperationsService.getEEEData()),
        fetchDataSource('people.capacity', () => PeopleService.getTalentCapacity()),
        fetchDataSource('people.benchStrength', () => PeopleService.getBenchStrength()),
      ]);

      // Consolidate results
      const consolidated = consolidateData(results);

      // Store in session memory
      setConsolidatedData(consolidated);

      // Show notifications
      showNotifications(consolidated);

      return consolidated;
    } catch (error: any) {
      toast.error('Unexpected error loading internal data', {
        description: error?.message || 'Please try again',
        duration: 4000,
      });
      return null;
    } finally {
      setIsLoading(false);
    }
  }, []);

  /**
   * Clear loaded data from session memory
   */
  const clearData = useCallback(() => {
    setConsolidatedData(null);
  }, []);

  return {
    loadInternalData,
    isLoading,
    consolidatedData,
    clearData,
  };
};

/**
 * Format consolidated data for LLM prompt injection
 */
export const formatDataForPrompt = (data: ConsolidatedInternalData): string => {
  const sections: string[] = [];

  sections.push('=== INTERNAL BGSW DATA ===\n');
  sections.push(`Data loaded at: ${new Date(data.loadedAt).toLocaleString()}`);
  sections.push(`Successfully loaded: ${data.successCount}/${data.totalCount} sources\n`);

  data.sources.forEach((source) => {
    if (source.status === 'success' && source.value) {
      sections.push(`\n--- Data Source: ${source.source} ---`);
      sections.push(`Status: Success`);
      sections.push(`Timestamp: ${new Date(source.timestamp).toLocaleString()}`);
      sections.push(`Data:`);
      sections.push(JSON.stringify(source.value, null, 2));
    } else {
      sections.push(`\n--- Data Source: ${source.source} ---`);
      sections.push(`Status: Failed`);
      sections.push(`Error: ${source.errorMessage || 'Unknown error'}`);
    }
  });

  sections.push('\n=== END INTERNAL BGSW DATA ===\n');

  return sections.join('\n');
};
