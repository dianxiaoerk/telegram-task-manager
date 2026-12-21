import { createContext, useContext } from 'react'
import type { ApiError } from './lib/api'
import type { Theme } from './lib/theme'
import type { Account, Session, Settings } from './types'

export interface WorkbenchContext {
  session: Session
  accounts: Account[]
  accountsError?: ApiError
  accountsLoading: boolean
  refreshAccounts: () => void
  settings?: Settings
  settingsError?: ApiError
  refreshSettings: () => void
  notify: (message: string) => void
  selectedAccountId?: string
  setSelectedAccountId?: (accountId: string) => void
  theme?: Theme
  toggleTheme?: () => void
  openCommandPalette?: () => void
}

export const Workbench = createContext<WorkbenchContext | null>(null)

export function useWorkbench() {
  const value = useContext(Workbench)
  if (!value) throw new Error('工作台尚未初始化')
  return value
}
