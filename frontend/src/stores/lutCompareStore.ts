import { includeProjectLuts } from "../project/workflowRuntime";
import { create } from "zustand";
import type { CompareResponse, LutInfo, LutInfoResponse } from "../api/types";
import { compareLuts, fetchLutInfo } from "../api/lut";
import { fetchLutList as apiFetchLutList } from "../api/converter";
import { lutErrorToVisibleMessage } from "./lutErrorMessages";

export interface LutCompareState {
  lutList: LutInfo[];
  lutListLoading: boolean;
  lutAName: string;
  lutBName: string;
  lutAInfo: LutInfoResponse | null;
  lutBInfo: LutInfoResponse | null;
  lutAInfoLoading: boolean;
  lutBInfoLoading: boolean;
  comparing: boolean;
  compareResult: CompareResponse | null;
  error: string | null;
}

export interface LutCompareActions {
  fetchLutList: () => Promise<void>;
  selectLutA: (name: string) => Promise<void>;
  selectLutB: (name: string) => Promise<void>;
  executeCompare: () => Promise<void>;
  clearError: () => void;
}

const DEFAULT_STATE: LutCompareState = {
  lutList: [],
  lutListLoading: false,
  lutAName: "",
  lutBName: "",
  lutAInfo: null,
  lutBInfo: null,
  lutAInfoLoading: false,
  lutBInfoLoading: false,
  comparing: false,
  compareResult: null,
  error: null,
};

let lutARequest = 0;
let lutBRequest = 0;
let compareRequest = 0;

export const useLutCompareStore = create<LutCompareState & LutCompareActions>(
  (set, get) => ({
    ...DEFAULT_STATE,

    fetchLutList: async () => {
      set({ lutListLoading: true, error: null });
      try {
        const response = await apiFetchLutList();
        set({ lutList: includeProjectLuts("lut-compare", response.luts, get().lutList), lutListLoading: false, error: null });
      } catch (err) {
        set({
          lutListLoading: false,
          error: lutErrorToVisibleMessage(err),
        });
      }
    },

    selectLutA: async (name: string) => {
      const request = ++lutARequest;
      compareRequest += 1;
      set({
        lutAName: name,
        lutAInfo: null,
        lutAInfoLoading: Boolean(name),
        comparing: false,
        compareResult: null,
        error: null,
      });

      if (!name) {
        return;
      }

      try {
        const info = await fetchLutInfo(name, "lut-compare");
        if (request !== lutARequest || get().lutAName !== name) {
          return;
        }
        set({
          lutAInfo: info,
          lutAInfoLoading: false,
        });
      } catch (err) {
        if (request !== lutARequest || get().lutAName !== name) {
          return;
        }
        set({
          lutAInfoLoading: false,
          error: lutErrorToVisibleMessage(err),
        });
      }
    },

    selectLutB: async (name: string) => {
      const request = ++lutBRequest;
      compareRequest += 1;
      set({
        lutBName: name,
        lutBInfo: null,
        lutBInfoLoading: Boolean(name),
        comparing: false,
        compareResult: null,
        error: null,
      });

      if (!name) {
        return;
      }

      try {
        const info = await fetchLutInfo(name, "lut-compare");
        if (request !== lutBRequest || get().lutBName !== name) {
          return;
        }
        set({
          lutBInfo: info,
          lutBInfoLoading: false,
        });
      } catch (err) {
        if (request !== lutBRequest || get().lutBName !== name) {
          return;
        }
        set({
          lutBInfoLoading: false,
          error: lutErrorToVisibleMessage(err),
        });
      }
    },

    executeCompare: async () => {
      const { lutAName, lutBName } = get();
      if (!lutAName || !lutBName) {
        return;
      }

      const request = ++compareRequest;
      const isCurrent = () => request === compareRequest
        && get().lutAName === lutAName && get().lutBName === lutBName;
      set({
        comparing: true,
        compareResult: null,
        error: null,
      });

      try {
        const result = await compareLuts({
          lut_a_name: lutAName,
          lut_b_name: lutBName,
          top_n: 10,
        });
        if (!isCurrent()) return;
        set({
          compareResult: result,
          comparing: false,
        });
      } catch (err) {
        if (!isCurrent()) return;
        set({
          comparing: false,
          error: lutErrorToVisibleMessage(err),
        });
      }
    },

    clearError: () => set({ error: null }),
  })
);
