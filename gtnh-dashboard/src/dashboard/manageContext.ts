import { createContext, useContext } from 'react'
import type { ListId } from './prefs'

// Opens the Manage dialog (provided by Dashboard), on the tab for the list the caller is about.
export const ManageContext = createContext<(tab?: ListId) => void>(() => {})
export const useManage = () => useContext(ManageContext)
