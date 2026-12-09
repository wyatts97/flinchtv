import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { api, ApiError } from '@/lib/api'
import { Button, Card, CardBody, Field, Input } from '@/components/ui'
import { appIconFiles, useAppIcon } from '@/lib/appIcon'

export default function Login() {
  const appIcon = useAppIcon()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const navigate = useNavigate()
  const queryClient = useQueryClient()

  const login = useMutation({
    mutationFn: () => api.login(username, password),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['session'] })
      toast.success('Welcome back')
      navigate('/')
    },
    onError: (error: ApiError) => toast.error(error.message),
  })

  return (
    <div className="grid min-h-screen place-items-center px-4">
      <div className="w-full max-w-sm">
        <div className="mb-6 flex flex-col items-center gap-2 text-center">
          <img src={appIconFiles(appIcon).tile} alt="" className="size-11 rounded-xl" />
          <h1 className="text-lg font-semibold text-white">Sign in to FlinchTV</h1>
        </div>
        <Card>
          <CardBody>
            <form
              className="space-y-4"
              onSubmit={(event) => {
                event.preventDefault()
                login.mutate()
              }}
            >
              <Field label="Username">
                <Input
                  value={username}
                  autoComplete="username"
                  autoFocus
                  onChange={(e) => setUsername(e.target.value)}
                />
              </Field>
              <Field label="Password">
                <Input
                  type="password"
                  value={password}
                  autoComplete="current-password"
                  onChange={(e) => setPassword(e.target.value)}
                />
              </Field>
              <Button
                type="submit"
                variant="primary"
                className="w-full justify-center"
                loading={login.isPending}
                disabled={!username || !password}
              >
                Sign in
              </Button>
            </form>
          </CardBody>
        </Card>
      </div>
    </div>
  )
}
