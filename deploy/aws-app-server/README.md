# Put an app on your own AWS server

One small server for the app MercurivOps deploys. MercurivOps itself stays on your computer. It never sees your AWS password or your SSH key.

**Cost:** about 20 US dollars a month for `t3.small` with its address and disk; check the [AWS calculator](https://calculator.aws) for your region. New AWS customers can choose the free plan, which uses credits and does not charge until you upgrade. The budget in the template warns by email; it does not stop the server.

## Steps

1. **Create the account** at aws.amazon.com and choose the *free* plan if it is offered. Turn on two-step sign-in (MFA).
2. **Make a key** on your computer, if you do not have one. Press Enter at each question, or set a passphrase and use `ssh-agent`.

   ```powershell
   ssh-keygen -t ed25519
   ```

   Copy the *public* half:

   ```powershell
   Get-Content "$HOME\.ssh\id_ed25519.pub" | Set-Clipboard
   ```

3. **Create the server.** In the AWS console open CloudFormation, choose *Create stack*, *Upload a template file*, and pick `server.yaml` from this folder. Fill in the public key, your own address with `/32` (search "what is my ip"), your email and the monthly limit. Leave the domain empty for a free test address.
4. **Wait** until the stack says `CREATE_COMPLETE`, then about three more minutes. The *Outputs* tab shows `ServerAddress`.
5. **Connect once**, to check the key and accept the server's fingerprint:

   ```powershell
   ssh ubuntu@SERVER_ADDRESS docker ps
   ```

   It should list `web-proxy`.
6. **Tell MercurivOps.** Add two lines to `.env`, then restart it. For the free test address, write the server address with dashes, for example `203-0-113-10`.

   ```
   MERCURIVOPS_APP_SERVER=ssh://ubuntu@203.0.113.10
   MERCURIVOPS_APP_SERVER_URL=https://203-0-113-10.sslip.io
   ```

The change card in chat then also shows **Put it on your server**.

## Good to know

- One server holds one project's app.
- If your home address changes, update the stack with the new one, or the connection stops working.
- Whoever holds the SSH key controls the server. Do not run anything else on it.
- The test address uses the free public service sslip.io. Use your own domain for anything real.
- To stop all cost, delete the stack in CloudFormation.
