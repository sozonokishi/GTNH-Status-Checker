import { createContext, useContext } from 'react'

// Opens the Manage dialog (provided by Dashboard).
export const ManageContext = createContext<() => void>(() => {})
export const useManage = () => useContext(ManageContext)
